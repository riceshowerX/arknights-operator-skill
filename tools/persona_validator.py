#!/usr/bin/env python3
"""
Persona 一致性验证器 —— 用角色已知对话验证生成 Persona 的准确度

这是 arknights-operator-skill 的核心差异化工具之一：
不只生成 Persona，还能量化验证它与角色实际对话的匹配程度。

用法:
    python persona_validator.py --persona ./persona.md --dialogues ./lines.txt --format plain
    python persona_validator.py --persona ./persona.md --dialogues ./voices.json --format prts-json

输出:
    JSON 格式的一致性报告，包含各层匹配度评分和具体违反示例
"""

import argparse
import csv
import io
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import cli
from shared_utils import atomic_write_text, load_json_safe, read_text_utf8, setup_logging

logger = setup_logging("persona_validator")


# ──────────────────────────────────────────────
# 综合评分权重（单一来源，避免两处复制漂移）
# ──────────────────────────────────────────────

#: 综合评分权重（六层核心权重 + 两个独立量化扩展维度）。
#: 核心六层权重保持原比例；``style_consistency`` / ``relationship_tone`` 仅在对应产物
#: 存在且检查未跳过时并入总分，由 _weighted_overall_score 在实际可用层之间按比例归一化
#: （扩展产物缺失时，六层加权结果与原算法完全一致）。
LAYER_WEIGHTS: dict[str, float] = {
    "layer0": 0.35,
    "layer1": 0.10,
    "layer2": 0.20,
    "layer3": 0.10,
    "layer4": 0.05,
    "layer5": 0.20,
    "style_consistency": 0.15,
    "relationship_tone": 0.05,
}


def _layer_has_testable_rules(layer_result: dict) -> bool:
    """该层是否存在可自动验证的规则。

    - ``skipped=True`` 的结果一律不计入总分（扩展检查在缺数据时返回 skipped=True 而非 100 分）；
    - 新结构结果带 ``testable_rules`` / ``testable_checks`` / ``testable_taboos`` 时要求计数 > 0；
    - 旧调用方（或合成字典）没有这些键且未标记 skipped 时视为可测，保持向后兼容。

    没有任何可测规则的层若按 100 分计入，会把总分系统性抬高（例如 W 样例中
    Layer 1/3/4/5 均无可测证据，却贡献了 45% 的权重 → 80.1 分 B 级）。
    """
    if not isinstance(layer_result, dict) or layer_result.get("skipped"):
        return False
    for key in ("testable_rules", "testable_checks", "testable_taboos"):
        if key in layer_result:
            return int(layer_result.get(key) or 0) > 0
    return True


def _weighted_overall_score(layer_results: dict[str, dict]) -> float:
    """按 :data:`LAYER_WEIGHTS` 对六层评分加权求和（仅计有可测规则的层）。

    无可测规则的层不计分，权重在剩余层之间按比例归一化；如果六层全部
    没有可测规则，返回 ``0.0``（调用方结合 ``scored_layers`` 标记为未评分）。

    Args:
        layer_results: ``{"layer0": {"score": ...}, ...}`` 形式的各层结果。

    Returns:
        未取整的加权总分。

    Note:
        刻意用显式左到右累加，而不是 ``sum(...)``：CPython 3.12+ 的 ``sum()`` 对浮点
        使用 Neumaier 补偿求和，结果与 3.x 的内联连加式可能有 1 ULP 差异。
        逐项累加与旧表达式**逐位相同**。
    """
    total = 0.0
    weight_sum = 0.0
    for layer, weight in LAYER_WEIGHTS.items():
        layer_result = layer_results.get(layer)
        if not isinstance(layer_result, dict):
            continue
        score = layer_result.get("score")
        if score is None or not _layer_has_testable_rules(layer_result):
            continue
        total += float(score) * weight
        weight_sum += weight
    if weight_sum <= 0:
        return 0.0
    return total / weight_sum


def _scored_layers(layer_results: dict[str, dict]) -> list[str]:
    """返回实际参与总分的层列表（有可测规则且 score 非空）。"""
    scored: list[str] = []
    for layer in LAYER_WEIGHTS:
        result = layer_results.get(layer)
        if isinstance(result, dict) and result.get("score") is not None and _layer_has_testable_rules(result):
            scored.append(layer)
    return scored


# ──────────────────────────────────────────────
# Persona 解析
# ──────────────────────────────────────────────


_PERSONA_LAYER_KEYS: tuple[str, ...] = (
    "layer0",
    "layer1",
    "layer2",
    "layer3",
    "layer4",
    "layer5",
    "correction",
)

# 中文自然标题别名（在剥掉前导序号后按 startswith 匹配；顺序即优先级）
_PERSONA_HEADING_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("layer0", ("核心性格", "核心人格", "底层性格", "核心底线")),
    ("layer1", ("身份与自我认知", "身份认知", "自我认知", "身份")),
    ("layer2", ("表达风格", "语言风格", "说话风格")),
    ("layer3", ("决策与判断机制", "决策与判断", "决策逻辑", "判断机制", "决策与价值观", "价值观")),
    ("layer4", ("关系行为模式", "关系行为", "关系模式", "人际关系")),
    ("layer5", ("边界与雷区", "边界与禁忌", "禁忌与边界", "禁忌边界", "雷区", "禁忌", "边界")),
)


def _classify_persona_heading(title: str, level: int = 2) -> str | None:
    """把 Markdown 标题文本归类到 Layer 0–5 或 Correction；未命中返回 None（表示非本规范小节）。

    显式 ``Layer N`` 在任意 ``#{1,4}`` 标题层级都信任（兼容 ``### Layer 0``）；
    中文自然别名与纠错区仅在 ``level <= 2`` 时切换主分区，避免 Layer 4 下的
    ``### 身份差异``、``### 边界感`` 等三级子标题因别名前缀误判而串层。
    """
    clean = title.replace("*", "").replace("`", "").strip()
    # 剥掉「一、」「1.」「1、」等人工序号后优先匹配行首 Layer N（避免误吞「附录：Layer 1 说明」）
    body = re.sub(r"^(?:第?[一二三四五六七八九十]+[、.．\s]*|[0-9]+[、.．][\s]*)", "", clean)
    m = re.match(r"^layer\s*([0-5])(?![0-9])", body, flags=re.IGNORECASE)
    if m:
        return f"layer{m.group(1)}"
    if level <= 2:
        lowered = clean.lower()
        if re.search(r"\bcorrections?\b", lowered) or clean.startswith("纠错") or clean.startswith("修正记录"):
            return "correction"
        # 剥掉序号后匹配中文别名前缀，避免把「附录：禁忌补充」误判为 Layer 5
        for layer_key, aliases in _PERSONA_HEADING_ALIASES:
            for alias in aliases:
                if body.startswith(alias):
                    return layer_key
    return None


def _strip_rule_markup(raw: str) -> str:
    text = raw.replace("**", "").replace("`", "").strip()
    return text


def _is_placeholder_rule(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    # 未替换的 {模板占位符} 或「资料不足」模板提示不应进入评分规则
    return stripped.startswith("{") or stripped.startswith("（资料不足") or stripped.startswith("(资料不足")


def _extract_rule_items(block_text: str) -> list[str]:
    """提取层级正文中的规则列表；无列表项时兼容散文体（如 Layer 1 段落式身份描述）。"""
    bullets: list[str] = []
    for raw_line in block_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(">"):
            continue
        m = re.match(r"^(?:[-*•]\s+|\d+[.、]\s*)(.+)$", line)
        if m:
            item = _strip_rule_markup(m.group(1))
            if not _is_placeholder_rule(item) and item not in bullets:
                bullets.append(item)
    if bullets:
        return bullets

    # 散文兼容：按句切分（供 Layer 1/3/4 等否定规则提取器自行筛出可测约束，非否定陈述句不会误判）
    prose: list[str] = []
    for raw_line in block_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(">") or set(line) <= {"-", "=", " "}:
            continue
        if "{" in line and "}" in line:
            continue
        cleaned = _strip_rule_markup(line.lstrip("> "))
        for sent in re.split(r"[。；;\n]+", cleaned):
            sent = sent.strip(" ，,：:（）()")
            if len(sent) >= 4 and not _is_placeholder_rule(sent) and sent not in prose:
                prose.append(sent)
                if len(prose) >= 20:
                    return prose
    return prose


def _split_keyword_tokens(raw: str) -> list[str]:
    """把「佣兵、麻烦，价钱」/「"佣兵" "麻烦"」等多分隔符写法解析为干净词列表。"""
    tokens: list[str] = []
    for m in re.finditer(r"「([^」]+)」|“([^”]+)”|\"([^\"]+)\"|([^、，,；;\s「」“”\"·]+)", raw):
        token = next((g for g in m.groups() if g), "").strip()
        token = token.strip("：:（）()[]【】'‘’")
        if token and not _is_placeholder_rule(token) and len(token) <= 12 and token not in tokens:
            tokens.append(token)
    return tokens


def _parse_layer2_style(text: str) -> dict[str, Any]:
    """从 Layer 2 文本提取口头禅、高频词、自称（兼容字段行与子小节散文）。"""
    style: dict[str, Any] = {}
    catch_match = re.search(r"(?:你的)?口头禅\s*[：:]\s*([^\n]+)", text)
    if catch_match:
        val = catch_match.group(1).strip()
        if val and not val.startswith("{"):
            style["catchphrases"] = val
    if "catchphrases" not in style:
        # 子小节标题「### 口头禅与高频词」下直接列引号短语的写法
        quoted = re.findall(r"[「\u201c\"]([^」\u201d\"\n]{1,24})[」\u201d\"]", text)
        if quoted:
            style["catchphrases"] = " ".join(f"「{p}」" for p in quoted[:8])

    freq_match = re.search(r"(?:你的)?高频词\s*[：:]\s*([^\n]+)", text)
    if freq_match:
        val = freq_match.group(1).strip()
        words = _split_keyword_tokens(val)
        if words:
            style["frequent_words"] = words

    self_ref_match = re.search(r"自称\s*[：:]\s*([^\n]+)", text)
    if self_ref_match:
        val = self_ref_match.group(1).strip()
        if val and not val.startswith("{"):
            style["self_reference"] = val
    return style


def parse_persona(filepath: str) -> dict:
    """从 ``persona.md`` 中提取各层可校验规则（标题树解析，容错别名/层级/散文写法）。

    返回键与历史版本完全兼容：
        layer0_rules / layer1_identity / layer2_style / layer3_values /
        layer4_relations / layer5_taboos / corrections

    相比旧版六段 ``^## Layer N`` 正则的改进：
      - 兼容 ``## 核心性格`` 等中文标题别名、``### Layer 0`` 三级标题与 ``Layer 3 · 决策`` 分隔符；
      - 层内 ``### 子标题`` 正确归属当前层，但遇到同级/更高级的非规范标题（如 ``## 附录``）
        立即停止，不会把附录误吞为规则或禁忌；
      - Layer 1 等层写散文段落时也能提取有效陈述句；未替换的 ``{占位符}`` 不再混入评分。
    """
    content = read_text_utf8(filepath).replace("\r\n", "\n")
    sections: dict[str, list[str]] = {key: [] for key in _PERSONA_LAYER_KEYS}

    active_key: str | None = None
    active_level = 2
    fence_char = ""
    fence_len = 0
    for raw_line in content.splitlines():
        stripped = raw_line.strip()
        fence_m = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if fence_char:
            # 围栏内部：无论出现 ```、`# 注释` 还是 `## Layer X` 示例，一律视为代码块内容不解析
            if (
                fence_m
                and fence_m.group(1)[0] == fence_char
                and len(fence_m.group(1)) >= fence_len
                and not fence_m.group(2).strip()
            ):
                fence_char = ""
                fence_len = 0
            continue
        if fence_m and not (fence_m.group(1)[0] == "`" and "`" in fence_m.group(2)):
            # 开启代码围栏（反引号围栏的 info string 内不允许再含反引号）
            fence_char = fence_m.group(1)[0]
            fence_len = len(fence_m.group(1))
            continue

        heading = re.match(r"^(#{1,4})\s+(.+?)\s*$", raw_line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2)
            key = _classify_persona_heading(title, level=level)
            if key is not None:
                active_key = key
                active_level = level
                sections[key].append(raw_line)
                continue
            if active_key is not None:
                if level <= active_level:
                    active_key = None
                else:
                    # 层内子标题（如 ### 身份差异 / ### 口头禅与高频词）：保留当前层归属，
                    # 标题带 # 存入 sections 供文本定位但不会被 _extract_rule_items 当规则提取
                    sections[active_key].append(raw_line)
            continue

        if active_key is not None:
            sections[active_key].append(raw_line)

    result: dict[str, Any] = {
        "layer0_rules": _extract_rule_items("\n".join(sections["layer0"])),
        "layer1_identity": _extract_rule_items("\n".join(sections["layer1"])),
        "layer2_style": _parse_layer2_style("\n".join(sections["layer2"])),
        "layer3_values": _extract_rule_items("\n".join(sections["layer3"])),
        "layer4_relations": _extract_rule_items("\n".join(sections["layer4"])),
        "layer5_taboos": _extract_rule_items("\n".join(sections["layer5"])),
        "corrections": [],
    }

    # 逐条过滤占位项：不能因某条真实纠错里出现「暂无」二字就把全部纠错一刀切清空
    placeholders = frozenset({"暂无", "（暂无）", "(暂无)", "暂无记录", "（暂无记录）", "(暂无记录)", "无", "无记录"})
    corrections: list[str] = []
    for raw_corr in sections["correction"]:
        line = raw_corr.strip()
        if not line or line.startswith("#") or line.startswith(">"):
            continue
        cleaned = _strip_rule_markup(re.sub(r"^(?:[-*•]\s+|\d+[.、]\s*)", "", line).strip())
        if not cleaned or cleaned in placeholders or cleaned.startswith("{") or cleaned in corrections:
            continue
        corrections.append(cleaned)
    result["corrections"] = corrections

    return result


# ──────────────────────────────────────────────
# 对话加载
# ──────────────────────────────────────────────


def load_dialogues(filepath: str, fmt: str = "plain") -> list[str]:
    """加载对话文本列表"""
    path = Path(filepath)
    content = read_text_utf8(path)

    if fmt == "prts-json":
        data = json.loads(content)
        if isinstance(data, dict) and isinstance(data.get("voice_lines"), list):
            return [
                v["text"].strip()
                for v in data["voice_lines"]
                if isinstance(v, dict) and isinstance(v.get("text"), str) and v.get("text", "").strip()
            ]
        if isinstance(data, dict) and isinstance(data.get("dialogues"), list):
            return [
                d["text"].strip()
                for d in data["dialogues"]
                if isinstance(d, dict)
                and d.get("is_target", True)
                and isinstance(d.get("text"), str)
                and d.get("text", "").strip()
            ]
        return []

    elif fmt == "csv":
        # 使用标准库 csv.reader：正确处理双引号包裹、内嵌逗号与双引号转义的台词
        lines: list[str] = []
        for i, row in enumerate(csv.reader(io.StringIO(content))):
            if not row or all(not cell.strip() for cell in row):
                continue
            if not lines and i == 0 and "label" in row[0].strip().lower():
                continue  # skip header（仅当首行第一列像 label 表头时）
            text = row[1] if len(row) >= 2 else row[0]
            text = text.strip()
            if text:
                lines.append(text)
        return lines

    else:  # plain
        lines = []
        for line in content.strip().split("\n"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            for sep in [":", "：", "|"]:
                if sep in line:
                    _, _, text = line.partition(sep)
                    lines.append(text.strip())
                    break
            else:
                lines.append(line)
        return lines


# ──────────────────────────────────────────────
# 对话/叙述区分
# ──────────────────────────────────────────────


def _is_likely_dialogue(text: str) -> bool:
    """
    判断文本是否更可能是角色直接说出的台词而非叙述性文本

    启发式规则：
    - 包含引号包裹的直接引语 → 是
    - 第一人称 + 口语化表达 → 是
    - 包含感叹号/问号等情绪标记 → 是
    - 纯叙述（第三人称、时间线、描述性语言）→ 否
    """
    # 有引号包裹的内容
    if re.search(r"[「\u201c\u2018].*[」\u201d\u2019]", text):
        return True

    # 有明显的口语化标记
    if re.search(r"[！!？?……—]", text) and len(text) < 60:
        return True

    # 包含第一人称且是短句（更像台词）
    if re.search(r"^(我|吾|我们|咱们)", text) and len(text) < 50:
        return True

    # 明显的叙述特征（年份、人名开头、长描述）
    if re.search(r"^泰拉历|^\d{4}|^[A-Z][a-z]+（|成立于|属于|是.*组织|是.*角色", text):
        return False

    # 超长文本（>200字）通常是叙述
    if len(text) > 200:
        return False

    # 默认：短文本倾向当作对话，长文本倾向当作叙述
    return len(text) < 80


def _filter_dialogue_lines(lines: list[str]) -> list[str]:
    """
    过滤输入文本，只保留可能是角色直接说出的台词

    这样可以避免叙述性文本（如时间线、关系描述）触发禁忌检测
    """
    return [line for line in lines if _is_likely_dialogue(line)]


# ──────────────────────────────────────────────
# 验证逻辑
# ──────────────────────────────────────────────


def _validate_negation_rules(dialogues: list[str], rules: list[str], layer_name: str) -> dict:
    """
    通用否定规则验证引擎（供 Layer 0/1/3/4 复用）

    从每条规则中提取否定模式，检测对话中是否存在违反。
    """
    violations = []
    passes = []

    for rule in rules:
        rule_violated = False
        violation_examples = []
        negation_patterns = _extract_negation_patterns(rule)

        if not negation_patterns:
            passes.append(rule[:100] + " (不可自动检测)")
            continue

        for i, dialogue in enumerate(dialogues):
            for pattern, description in negation_patterns:
                if re.search(pattern, dialogue):
                    rule_violated = True
                    violation_examples.append(
                        {
                            "dialogue_index": i + 1,
                            "dialogue": dialogue[:100],
                            "violation": description,
                        }
                    )

        if rule_violated:
            violations.append(
                {
                    "rule": rule[:100],
                    "violation_count": len(violation_examples),
                    "examples": violation_examples[:3],
                }
            )
        else:
            passes.append(rule[:100])

    total = len(rules)
    untestable_count = sum(1 for p in passes if "不可自动检测" in p)
    testable = total - untestable_count
    testable_passes = [p for p in passes if "不可自动检测" not in p]
    pass_count = len(testable_passes)
    # 没有可测规则时不伪造 100 分；仅在 None 时不计入总分
    score = round(pass_count / testable * 100, 1) if testable > 0 else None

    return {
        "score": score,
        "total_rules": total,
        "testable_rules": testable,
        "passed": pass_count,
        # 只统计「确实检出否定模式」的规则数。
        # 原实现为 total - pass_count，把「不可自动检测」也算成违反，导致报告自相矛盾
        # （score=100 时 violated>0）。
        "violated": len(violations),
        "untestable": untestable_count,
        "violations": violations,
        "pass_examples": passes[:5],
    }


def validate_layer0(dialogues: list[str], rules: list[str]) -> dict:
    """验证对话是否违反 Layer 0 规则"""
    return _validate_negation_rules(dialogues, rules, "Layer 0")


def _extract_negation_patterns(rule: str) -> list[tuple[str, str]]:
    """
    从 Layer 0 规则文本中提取可检测的否定模式

    支持两种提取方式：
    1. 内置模式匹配（常见否定结构）
    2. 从引号内容提取（规则中的具体反例）
    """
    patterns = []

    # === 内置模式 ===

    # "从不用感叹号" / "没有感叹号" / "不用感叹号"
    if re.search(r"不.*感叹号|没有感叹号|不用！", rule):
        patterns.append((r"[！!]", "使用了感叹号"))

    # "从不用命令" / "不用命令口吻"
    if re.search(r"不.*命令", rule):
        patterns.append((r"命令|给我|必须|立刻|马上", "使用了命令式语气"))

    # "不说'xxx'" / "从不说'xxx'" / "不用'xxx'"
    say_negation = re.findall(r"不(?:会|用|说|能)?[「\u201c\u2018]([^」\u201d\u2019]{2,20})[」\u201d\u2019]", rule)
    for phrase in say_negation:
        patterns.append((re.escape(phrase), f"使用了'{phrase}'"))

    # "不会哭" / "不会流泪"
    if re.search(r"不.*(?:哭|流泪|泪水)", rule):
        patterns.append((r"哭了|流泪|泪流|泪水", "出现了哭泣描写"))

    # "不会咆哮" / "不会吼"
    if re.search(r"不.*(?:咆哮|吼|大喊)", rule):
        patterns.append((r"咆哮|怒吼|大吼|吼道|大喊", "出现了咆哮描写"))

    # "从不说/从不用/从不会 + 引号内容" — 通用否定结构，仅提取引号内的具体反例
    # 避免匹配过宽：只从引号内容中提取，不匹配自由文本
    # 同时去重：跳过已被前面 "不说/不用/不会" 捕获的短语
    already_matched = {p for p, _ in patterns}
    never_say = re.findall(r"从不(?:会|用|说|能)?[「\u201c\u2018]([^」\u201d\u2019]{2,20})[」\u201d\u2019]", rule)
    for phrase in never_say:
        escaped = re.escape(phrase)
        if escaped not in already_matched:
            patterns.append((escaped, f"使用了'{phrase}'"))

    # === 通用否定模式提取 ===
    # 覆盖 "不得直接称呼博士为玩家"、"禁止提及罗德岛是游戏"、
    # "不应表现出现代知识"、"不会用现代俚语" 等结构
    # 策略：提取否定词后的核心动作短语（2-10字），检测对话中是否出现该动作
    negation_prefixes = r"不(?:会|用|说|能|应|得|宜)?|禁止|不得|不应|不会|没有|从不|无需|勿|别|莫"
    # 匹配 "否定词 + 动词 + 宾语" 结构，提取后续 2-10 个中文字符作为核心动作
    generic_negations = re.findall(rf"(?:{negation_prefixes})([^，。；！？\n\r]{{2,10}})", rule)
    already_matched = {p for p, _ in patterns}
    for action in generic_negations:
        action = action.strip()
        if len(action) < 2:
            continue
        # 避免提取到已经被更精确模式覆盖的内容
        # 也避免提取纯标点或数字
        if not re.search(r"[\u4e00-\u9fff]", action):
            continue
        escaped = re.escape(action)
        if escaped not in already_matched:
            patterns.append((escaped, f"违反了'{action}'约束"))
            already_matched.add(escaped)

    # === 从引号内容提取反例 ===
    # 规则中常见格式："不应该'xxx'，应该'yyy'"
    # 我们检测 'xxx'（反例）是否出现在对话中
    # 去重：跳过已被前面模式捕获的短语
    already_matched = {p for p, _ in patterns}
    quoted_phrases = re.findall(r"[「\u201c\u2018]([^」\u201d\u2019]+)[」\u201d\u2019]", rule)
    # 检查引号内容是否在"不"后面 → 是反例
    for phrase in quoted_phrases:
        # 如果引号内容在"不"后面，说明这是反例，应该检测
        if re.search(rf"不[^」\u201d\u2019]*{re.escape(phrase)}", rule) and len(phrase) >= 2:
            escaped = re.escape(phrase)
            if escaped not in already_matched:
                patterns.append((escaped, f"使用了反例表达'{phrase}'"))

    return patterns


def validate_layer2_style(dialogues: list[str], style: dict) -> dict:
    """
    验证对话是否符合 Layer 2 表达风格

    检测项：
    1. 口头禅是否出现在对话中
    2. 高频词是否确实高频
    3. 自称模式是否一致
    """
    checks = []

    # 口头禅检测
    catchphrases = style.get("catchphrases", "")
    if catchphrases:
        # 提取引号中的口头禅（支持中文引号「」、弯引号""、直引号""）
        phrases = re.findall(r'[「\u201c"]([^」\u201d"]+)[」\u201d"]', catchphrases)
        if not phrases:
            phrases = [w.strip() for w in catchphrases.split("、") if w.strip()]

        for phrase in phrases:
            # 去掉引号标记，只检测核心词
            # 去掉首尾可能的引号标记（逐字符剥离更安全）
            clean_phrase = phrase.strip()
            for q in ("「", "」", "“", "”", "‘", "’"):
                clean_phrase = clean_phrase.removeprefix(q).removesuffix(q)
            if not clean_phrase:
                continue
            count = sum(1 for d in dialogues if clean_phrase in d)
            freq = round(count / len(dialogues) * 100, 1) if dialogues else 0
            checks.append(
                {
                    "type": "catchphrase",
                    "item": clean_phrase,
                    "occurrence_count": count,
                    "frequency_pct": freq,
                    # 口头禅是特征用语而非每句必说：出现即一致；未出现记为中性 not_observed，
                    # 不再因「这段台词没说口头禅」而扣分拉低 overall_score。
                    "status": "consistent" if count > 0 else "not_observed",
                }
            )

    # 高频词检测
    freq_words = style.get("frequent_words", [])
    for word in freq_words:
        if not isinstance(word, str) or not word:
            continue
        count = sum(d.count(word) for d in dialogues)
        hit_lines = sum(1 for d in dialogues if word in d)
        line_ratio = round(hit_lines / len(dialogues) * 100, 1) if dialogues else 0.0
        if count >= 3 or line_ratio >= 20.0:
            status = "frequent"
        elif count > 0:
            status = "consistent"
        else:
            status = "not_observed"
        checks.append(
            {
                "type": "frequent_word",
                "item": word,
                "occurrence_count": count,
                "frequency_pct": line_ratio,
                "status": status,
            }
        )

    # 自称模式检测
    self_ref = style.get("self_reference", "")
    if "省略" in self_ref or "极少" in self_ref:
        # 检查"我"的使用频率
        wo_count = sum(d.count("我") for d in dialogues)
        avg_per_line = round(wo_count / len(dialogues), 2) if dialogues else 0
        checks.append(
            {
                "type": "self_reference",
                "item": "我",
                "occurrence_count": wo_count,
                "avg_per_line": avg_per_line,
                "expected": "low",
                "status": "consistent" if avg_per_line < 1.0 else "inconsistent",
            }
        )

    consistent = sum(1 for c in checks if c["status"] in ["consistent", "frequent"])
    scored_total = sum(1 for c in checks if c["status"] in ["consistent", "frequent", "inconsistent"])
    # 无有效计分项（如全部特征词均未出现且无自称约束）时 score=None，不虚报 0 分或 100 分
    score = round(consistent / scored_total * 100, 1) if scored_total > 0 else None

    return {
        "score": score,
        "checks": checks,
        "testable_checks": scored_total,
    }


def validate_layer5_taboos(dialogues: list[str], taboos: list[str]) -> dict:
    """
    验证对话是否触碰 Layer 5 禁忌

    改进：只检测可能是角色直接说出的台词，跳过叙述性文本，
    避免将时间线、关系描述等叙述内容误判为角色违反禁忌。
    """
    # 过滤出可能是角色台词的行
    dialogue_lines = _filter_dialogue_lines(dialogues)

    hits = []
    testable_taboos = 0
    violated_taboos = 0
    violation_lines_total = 0

    for taboo in taboos:
        # 提取禁忌中的核心词
        keywords = _extract_taboo_keywords(taboo)
        if not keywords:
            continue  # 没有可检测关键词的禁忌不计入可测规则
        testable_taboos += 1

        taboo_hit = False
        for _i, dialogue in enumerate(dialogue_lines):
            matched_kws = [kw for kw in keywords if kw in dialogue]
            if matched_kws:
                taboo_hit = True
                # 同一条台词命中同一禁忌的多个关键词只记一次违规（旧实现按关键词数重复累加扣到 0 分）
                violation_lines_total += 1
                hits.append(
                    {
                        "taboo": taboo[:80],
                        "keywords": matched_kws,
                        "keyword": matched_kws[0],
                        "dialogue": dialogue[:100],
                    }
                )
        if taboo_hit:
            violated_taboos += 1

    # 与 Layer 0/1/3/4 对齐为「规则通过率」口径（百分比 0-100），避免按命中次数扣分导致量纲不一致
    score = None if testable_taboos == 0 else round((testable_taboos - violated_taboos) / testable_taboos * 100, 1)

    return {
        "score": score,
        "taboo_count": len(taboos),
        "testable_taboos": testable_taboos,
        "violated_taboos": violated_taboos,
        "total_lines": len(dialogues),
        "dialogue_lines_checked": len(dialogue_lines),
        "narrative_lines_skipped": len(dialogues) - len(dialogue_lines),
        "violation_count": violation_lines_total,
        "violations": hits[:5],
    }


# ──────────────────────────────────────────────
# 扩展验证维度
# ──────────────────────────────────────────────

# 风格一致性检查读取的 4 个维度：扁平 key（旧）←→ dimensions 内的嵌套 key（新）
_STYLE_DIM_KEYS: dict[str, str] = {
    "sentence_length": "1_sentence_length",
    "pause_markers": "2_pause_markers",
    "emotion": "4_emotion_vocabulary",
    "rhetoric": "5_rhetoric_patterns",
}


def _resolve_style_dims(fingerprint: dict) -> tuple[dict[str, dict], bool]:
    """双读指纹维度：新结构 dimensions["N_xxx"] 优先，扁平 key 兜底。

    生产环境的 fingerprint.json 是 {"global": {"dimensions": {"1_sentence_length": ...}}}，
    而旧实现只读扁平 key（fingerprint["sentence_length"]），取不到时四个维度全空
    → 恒 100 分。此处先读新结构，再回退旧结构，阈值一律不变。

    Args:
        fingerprint: 指纹数据

    Returns:
        (维度字典, 是否全部缺失)；「全部缺失」为 True 时调用方应保持原行为（返回 skipped）
    """
    dimensions: dict = {}
    global_part = fingerprint.get("global")
    if isinstance(global_part, dict):
        inner = global_part.get("dimensions")
        if isinstance(inner, dict):
            dimensions = inner
    if not dimensions:
        inner = fingerprint.get("dimensions")
        if isinstance(inner, dict):
            dimensions = inner

    resolved: dict[str, dict] = {}
    found = 0
    for flat_key, nested_key in _STYLE_DIM_KEYS.items():
        nested_value = dimensions.get(nested_key)
        if isinstance(nested_value, dict) and nested_value:
            resolved[flat_key] = nested_value
            found += 1
            continue
        flat_value = fingerprint.get(flat_key)
        resolved[flat_key] = flat_value if isinstance(flat_value, dict) else {}
        if resolved[flat_key]:
            found += 1

    return resolved, found == 0


def validate_style_consistency(dialogues: list[str], fingerprint: dict) -> dict:
    """
    验证 Persona 描述与实际对话指纹的一致性

    检测项：
    1. 句式长度分布是否匹配
    2. 情感分布是否匹配
    3. 停顿习惯是否匹配
    4. 修辞偏好是否匹配

    Args:
        dialogues: 角色对话列表
        fingerprint: dialogue_fingerprint 的分析结果

    Returns:
        一致性报告，包含各维度的匹配度和具体问题
    """
    issues = []
    checks = []

    if not fingerprint:
        return {
            "score": None,
            "checks": [],
            "issues": [],
            "testable_checks": 0,
            "skipped": True,
            "note": "无指纹数据，跳过一致性检查",
        }

    # 双读维度；四个 key 全缺失时不计入总分（score=None + skipped=True）
    dims, all_missing = _resolve_style_dims(fingerprint)
    if all_missing:
        return {"score": None, "checks": [], "issues": [], "testable_checks": 0, "skipped": True}

    # 1. 句式长度一致性
    sentence_length = dims["sentence_length"]
    if sentence_length:
        median_len = sentence_length.get("median", 0)
        sentence_length.get("rhythm", "")

        # 计算实际对话的中位数长度
        actual_lengths = [len(d) for d in dialogues if d]
        if actual_lengths:
            import statistics

            actual_median = statistics.median(actual_lengths)
            deviation = abs(actual_median - median_len) / max(median_len, 1)

            checks.append(
                {
                    "type": "sentence_length",
                    "expected_median": median_len,
                    "actual_median": round(actual_median, 1),
                    "deviation_pct": round(deviation * 100, 1),
                    "status": "consistent" if deviation < 0.3 else "inconsistent",
                }
            )

            if deviation >= 0.3:
                issues.append(
                    {
                        "type": "style_mismatch",
                        "detail": f"句式长度中位数偏差 {round(deviation * 100, 1)}%（预期 {median_len}，实际 {round(actual_median, 1)}）",  # noqa: E501  (中文消息折行破坏可读性)
                    }
                )

    # 2. 停顿习惯一致性
    pause_markers = dims["pause_markers"]
    if pause_markers:
        ellipsis_pct = pause_markers.get("ellipsis_pct", 0)

        # 计算实际省略号频率
        ellipsis_count = sum(1 for d in dialogues if "……" in d or "..." in d)
        actual_ellipsis_pct = round(ellipsis_count / len(dialogues) * 100, 1) if dialogues else 0

        checks.append(
            {
                "type": "ellipsis_frequency",
                "expected_pct": ellipsis_pct,
                "actual_pct": actual_ellipsis_pct,
                "status": "consistent" if abs(actual_ellipsis_pct - ellipsis_pct) < 15 else "inconsistent",
            }
        )

        if abs(actual_ellipsis_pct - ellipsis_pct) >= 15:
            issues.append(
                {
                    "type": "style_mismatch",
                    "detail": f"省略号频率偏差较大（预期 {ellipsis_pct}%，实际 {actual_ellipsis_pct}%）",
                }
            )

    # 3. 情感分布一致性
    emotion = dims["emotion"]
    if emotion:
        dominant = emotion.get("dominant", "")
        spectrum = emotion.get("spectrum", [])
        # 防御：新结构的 4_emotion_vocabulary 用 spectrum_pct（dict），
        # 若调用方传入 dict 形式的 spectrum，先转成 (名称, 比例) 列表再切片。
        if not spectrum:
            spectrum = emotion.get("spectrum_pct", [])
        if isinstance(spectrum, dict):
            spectrum = list(spectrum.items())
        elif not isinstance(spectrum, list):
            spectrum = []

        checks.append(
            {
                "type": "emotion_dominant",
                "expected": dominant,
                "spectrum": spectrum[:5],
                "status": "info",
            }
        )

    # 4. 修辞偏好一致性
    rhetoric = dims["rhetoric"]
    if rhetoric:
        rhetorical_q_pct = rhetoric.get("rhetorical_question_pct", 0)
        rhetoric.get("metaphor_pct", 0)

        # 计算实际反问频率
        question_count = sum(1 for d in dialogues if "？" in d or "?" in d)
        actual_q_pct = round(question_count / len(dialogues) * 100, 1) if dialogues else 0

        checks.append(
            {
                "type": "rhetorical_question",
                "expected_pct": rhetorical_q_pct,
                "actual_pct": actual_q_pct,
                "status": "consistent" if abs(actual_q_pct - rhetorical_q_pct) < 20 else "inconsistent",
            }
        )

    # 计算综合评分（仅有 status 为 consistent/inconsistent 的维度参与，全为 info 时不虚报 100 分）
    consistent_count = sum(1 for c in checks if c.get("status") == "consistent")
    total_checks = len([c for c in checks if c.get("status") in ("consistent", "inconsistent")])
    score = round(consistent_count / total_checks * 100, 1) if total_checks > 0 else None

    return {
        "score": score,
        "checks": checks,
        "issues": issues,
        "testable_checks": total_checks,
    }


def validate_behavior_consistency(dialogues: list[str], persona: dict) -> dict:
    """
    验证对话行为模式是否与 Persona 描述一致

    检测项：
    1. Layer 0 规则是否在实际对话中被遵守
    2. 情感表达是否与 Layer 3 价值观一致
    3. 对不同对象的态度差异是否符合 Layer 4

    Args:
        dialogues: 角色对话列表
        persona: 解析后的 persona 数据

    Returns:
        行为一致性报告
    """
    issues = []
    checks = []

    # 1. Layer 0 核心规则遵守情况
    layer0_rules = persona.get("layer0_rules", [])
    if layer0_rules:
        layer0_result = validate_layer0(dialogues, layer0_rules)
        layer0_score = layer0_result.get("score")
        if layer0_score is not None:
            checks.append(
                {
                    "type": "layer0_compliance",
                    "score": layer0_score,
                    "violations": layer0_result.get("violated", 0),
                    "status": "consistent" if layer0_score >= 80 else "inconsistent",
                }
            )

            if layer0_score < 80:
                issues.append(
                    {
                        "type": "behavior_violation",
                        "detail": f"Layer 0 核心规则遵守率仅 {layer0_score}%",
                        "violations": layer0_result.get("violations", [])[:3],
                    }
                )

    # 2. Layer 5 禁忌遵守情况
    layer5_taboos = persona.get("layer5_taboos", [])
    if layer5_taboos:
        layer5_result = validate_layer5_taboos(dialogues, layer5_taboos)
        layer5_score = layer5_result.get("score")
        if layer5_score is not None:
            checks.append(
                {
                    "type": "layer5_compliance",
                    "score": layer5_score,
                    "violations": layer5_result.get("violation_count", 0),
                    "status": "consistent" if layer5_score >= 90 else "inconsistent",
                }
            )

        if layer5_result.get("violation_count", 0) > 0:
            issues.append(
                {
                    "type": "taboo_violation",
                    "detail": f"发现 {layer5_result.get('violation_count', 0)} 处禁忌违反",
                    "violations": layer5_result.get("violations", [])[:3],
                }
            )

    # 计算综合评分：没有可测规则时不伪造 100 分
    consistent_count = sum(1 for c in checks if c.get("status") == "consistent")
    total_checks = len(checks)
    score = round(consistent_count / total_checks * 100, 1) if total_checks > 0 else None

    return {
        "score": score,
        "checks": checks,
        "issues": issues,
    }


def _build_extended_checks(
    persona: dict,
    dialogues: list[str],
    base_dir: Path | None = None,
    context_relations: list | None = None,
) -> dict[str, Any]:
    """汇总三个补充校验器的结果（写入报告的 extended_checks 字段）

    说明：其中 ``style_consistency`` 与 ``relationship_tone`` 提供六层文本规则之外的独立量化信号
    （对话指纹与关系图谱），在全局总分中按 ``LAYER_WEIGHTS`` 融合（缺数据 skipped 时自动剔除）；
    ``behavior_consistency`` 是对 Layer 0/5 行为的交叉复核汇总，为避免重复计分仅作参考展示。
    """
    extended: dict[str, Any] = {
        "behavior_consistency": validate_behavior_consistency(dialogues, persona),
    }
    if base_dir is not None:
        fp = load_json_safe(base_dir / "fingerprint.json")
        if isinstance(fp, dict) and fp:
            extended["style_consistency"] = validate_style_consistency(dialogues, fp)

    graph_payload: dict[str, Any] | None = None
    if isinstance(context_relations, list) and context_relations:
        graph_payload = {"annotated_relations": context_relations}
    elif base_dir is not None:
        loaded = load_json_safe(base_dir / "relationship_graph.json")
        if isinstance(loaded, dict) and loaded:
            graph_payload = loaded
    if graph_payload is not None:
        extended["relationship_tone"] = validate_relationship_tone(dialogues, persona, graph_payload)

    return extended


def validate_relationship_tone(dialogues: list[str], persona: dict, relationship_graph: dict) -> dict:
    """
    验证对不同对象的语气差异是否符合 Layer 4 关系行为模式

    检测项：
    1. 对不同关系类型的语气差异
    2. 亲密度表达是否与关系图谱一致

    Args:
        dialogues: 角色对话列表（需包含 interlocutor 信息）
        persona: 解析后的 persona 数据
        relationship_graph: 关系图谱数据

    Returns:
        关系语气一致性报告
    """
    issues = []
    checks = []

    layer4_relations = persona.get("layer4_relations", [])
    if not layer4_relations:
        return {
            "score": None,
            "checks": [],
            "issues": [],
            "testable_checks": 0,
            "skipped": True,
            "note": "无 Layer 4 规则，跳过关系语气检查",
        }

    # 检查是否有关系图谱数据
    if not relationship_graph:
        return {
            "score": None,
            "checks": [],
            "issues": [],
            "testable_checks": 0,
            "skipped": True,
            "note": "无关系图谱数据，跳过关系语气检查",
        }

    # 提取关系类型（兼容生产字段 annotated_relations / relations / global_graph.edges 与 to / target）
    if not isinstance(relationship_graph, dict):
        return {
            "score": None,
            "checks": [],
            "issues": [],
            "testable_checks": 0,
            "skipped": True,
            "note": "关系图谱格式非对象，跳过关系语气检查",
        }
    relations = relationship_graph.get("annotated_relations") or relationship_graph.get("relations")
    if not relations and isinstance(relationship_graph.get("global_graph"), dict):
        relations = relationship_graph["global_graph"].get("edges")
    if not isinstance(relations, list) or not relations:
        return {
            "score": None,
            "checks": [],
            "issues": [],
            "testable_checks": 0,
            "skipped": True,
            "note": "关系图谱为空，跳过关系语气检查",
        }

    # 统计不同关系类型的语气特征
    tone_by_relation: dict[str, list] = {}
    for rel in relations:
        if not isinstance(rel, dict):
            continue
        target = rel.get("to") or rel.get("target") or ""
        rel_type = rel.get("type", "unknown")
        strength = rel.get("strength") if isinstance(rel.get("strength"), (int, float)) else 0

        if target and rel_type:
            tone_by_relation.setdefault(rel_type, []).append(
                {
                    "target": target,
                    "strength": strength,
                }
            )

    checks.append(
        {
            "type": "relationship_coverage",
            "relation_types": list(tone_by_relation.keys()),
            "status": "info",
        }
    )

    # 检查 Layer 4 规则是否被覆盖
    covered_types = set(tone_by_relation.keys())
    for rule in layer4_relations:
        # 提取规则中提到的关系类型
        for rel_type in ["博士", "战友", "敌人", "亲人", "下属", "上级"]:
            if rel_type in rule and rel_type not in covered_types:
                issues.append(
                    {
                        "type": "uncovered_relation",
                        "detail": f"Layer 4 规则提及「{rel_type}」但关系图谱中无此类型数据",
                    }
                )

    score = 100 - len(issues) * 10
    score = max(0, score)

    return {
        "score": score,
        "checks": checks,
        "issues": issues,
        "testable_checks": 1,
    }


def _extract_taboo_keywords(taboo: str) -> list[str]:
    """从禁忌描述中提取可检测的关键词"""
    keywords = []

    # 检测引号中的词（优先级最高，最精确）
    quoted = re.findall(r"[「\u201c\u2018]([^」\u201d\u2019]+)[」\u201d\u2019]", taboo)
    for q in quoted:
        if len(q) >= 2:  # 只用 2 字以上关键词，避免单字误报
            keywords.append(q)

    # 检测常见的敏感行为词（仅 2 字以上）
    sensitive = ["牺牲", "棋子", "放弃", "消灭", "贱民", "低等"]
    for s in sensitive:
        if s in taboo and s not in keywords:
            keywords.append(s)

    # 注意：不再包含"杀"和"死"等单字关键词，
    # 因为在叙述文本中误报率极高（如"以勒什死去"）
    # 如果需要检测死亡相关，用更精确的 2 字词组
    death_phrases = ["去死", "杀了", "弄死", "处死"]
    for s in death_phrases:
        if s in taboo:
            keywords.append(s)

    return keywords


def validate_layer1_identity(dialogues: list[str], rules: list[str]) -> dict:
    """验证对话是否违反 Layer 1 身份与自我认知规则"""
    return _validate_negation_rules(dialogues, rules, "Layer 1")


def validate_layer3_values(dialogues: list[str], rules: list[str]) -> dict:
    """验证对话是否违反 Layer 3 决策与判断机制规则"""
    return _validate_negation_rules(dialogues, rules, "Layer 3")


def validate_layer4_relations(dialogues: list[str], rules: list[str]) -> dict:
    """验证对话是否违反 Layer 4 关系行为模式规则"""
    return _validate_negation_rules(dialogues, rules, "Layer 4")


# ──────────────────────────────────────────────
# 主验证流程
# ──────────────────────────────────────────────


def validate(persona_path: str, dialogues_path: str, fmt: str = "plain") -> dict:
    """执行完整的 Persona 一致性验证"""
    persona = parse_persona(persona_path)
    dialogues = load_dialogues(dialogues_path, fmt)

    dialogues = [d.strip() for d in dialogues if isinstance(d, str) and d.strip()]
    if not dialogues:
        return {"error": "未找到任何对话数据", "score": 0, "overall_score": 0}

    # 各层验证
    layer0_result = validate_layer0(dialogues, persona["layer0_rules"])
    layer1_result = validate_layer1_identity(dialogues, persona["layer1_identity"])
    layer2_result = validate_layer2_style(dialogues, persona["layer2_style"])
    layer3_result = validate_layer3_values(dialogues, persona["layer3_values"])
    layer4_result = validate_layer4_relations(dialogues, persona["layer4_relations"])
    layer5_result = validate_layer5_taboos(dialogues, persona["layer5_taboos"])

    # 综合评分（Layer 0 权重最高；有独立证据的扩展维度一并融合，权重见 LAYER_WEIGHTS）
    extended = _build_extended_checks(persona, dialogues, Path(dialogues_path).parent)
    layers = {
        "layer0": layer0_result,
        "layer1": layer1_result,
        "layer2": layer2_result,
        "layer3": layer3_result,
        "layer4": layer4_result,
        "layer5": layer5_result,
    }
    for ext_key in ("style_consistency", "relationship_tone"):
        if ext_key in extended:
            layers[ext_key] = extended[ext_key]
    overall_score = _weighted_overall_score(layers)
    scored_layers = _scored_layers(layers)
    grade = _score_to_grade(overall_score) if scored_layers else "未评分 — 没有可自动验证的规则"

    return {
        "overall_score": round(overall_score, 1),
        "dialogue_count": len(dialogues),
        "layer0_core_personality": layer0_result,
        "layer1_identity": layer1_result,
        "layer2_expression_style": layer2_result,
        "layer3_values": layer3_result,
        "layer4_relations": layer4_result,
        "layer5_boundaries": layer5_result,
        "corrections_count": len(persona["corrections"]),
        "scored_layers": scored_layers,
        "grade": grade,
        "extended_checks": extended,
    }


def _score_to_grade(score: float) -> str:
    if score >= 90:
        return "A — 高度一致，Persona 准确反映角色特征"
    elif score >= 75:
        return "B — 基本一致，存在少量违反需修正"
    elif score >= 60:
        return "C — 部分一致，需要补充 Correction 或调整 Layer 0"
    else:
        return "D — 严重不一致，建议重写 Persona"


# ──────────────────────────────────────────────
# 语境化验证（升级新增）
# ──────────────────────────────────────────────


def validate_with_context(persona_path: str, context_path: str) -> dict:
    """
    基于 context.json 的多切片验证

    按 period 和 interlocutor 分片验证 Persona，
    检查各层规则在不同场景下的一致性。
    """
    persona = parse_persona(persona_path)

    context = load_json_safe(context_path)
    if not isinstance(context, dict):
        return {"error": "context.json 顶层不是 JSON 对象", "score": 0, "overall_score": 0}

    raw_lines = context.get("annotated_lines", [])
    lines = [ln for ln in raw_lines if isinstance(ln, dict)] if isinstance(raw_lines, list) else []

    # 一次遍历按维度分桶：防御 context=None、非 str 的 text / phase（不可哈希对象会导致 TypeError）
    all_dialogues: list[str] = []
    by_phase: dict[str, list[str]] = {}
    by_interlocutor: dict[str, list[str]] = {}
    by_situation: dict[str, list[str]] = {}
    by_source: dict[str, list[str]] = {}

    for line in lines:
        text = line.get("text")
        if line.get("source") == "archive" or not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()
        all_dialogues.append(text)

        ctx_info = line.get("context")
        if not isinstance(ctx_info, dict):
            ctx_info = {}
        phase = ctx_info.get("phase")
        if isinstance(phase, str) and phase and phase != "unknown":
            by_phase.setdefault(phase, []).append(text)
        person = ctx_info.get("interlocutor")
        if isinstance(person, str) and person and person != "unknown":
            by_interlocutor.setdefault(person, []).append(text)
        situation = ctx_info.get("situation_type")
        if isinstance(situation, str) and situation and situation != "unknown":
            by_situation.setdefault(situation, []).append(text)
        src = line.get("source") or "unknown"
        if isinstance(src, str) and src != "archive":
            by_source.setdefault(src, []).append(text)

    if not all_dialogues:
        return {"error": "context.json 中无可用对话数据", "score": 0, "overall_score": 0}

    # 全局验证
    global_result = _validate_against_dialogues(persona, all_dialogues)

    # 按 period 分片验证
    phase_results = {}
    MIN_SLICE_SIZE = 2  # noqa: N806  (模块常量风格)
    for phase, phase_dialogues in by_phase.items():
        if len(phase_dialogues) >= MIN_SLICE_SIZE:
            result = _validate_against_dialogues(persona, phase_dialogues)
            result["_sample_size"] = len(phase_dialogues)
            result["_confidence"] = _confidence_level(len(phase_dialogues))
            phase_results[phase] = result

    # 按 interlocutor 分片验证
    interlocutor_results = {}
    for person, person_dialogues in by_interlocutor.items():
        if len(person_dialogues) >= MIN_SLICE_SIZE:
            result = _validate_against_dialogues(persona, person_dialogues)
            result["_sample_size"] = len(person_dialogues)
            result["_confidence"] = _confidence_level(len(person_dialogues))
            interlocutor_results[person] = result

    # 按 situation_type 分片验证
    situation_results = {}
    for situation, situation_dialogues in by_situation.items():
        if len(situation_dialogues) >= MIN_SLICE_SIZE:
            result = _validate_against_dialogues(persona, situation_dialogues)
            result["_sample_size"] = len(situation_dialogues)
            result["_confidence"] = _confidence_level(len(situation_dialogues))
            situation_results[situation] = result

    # 按 source 分片验证（voice vs story）
    source_results = {}
    for src, src_dialogues in by_source.items():
        if len(src_dialogues) >= MIN_SLICE_SIZE:
            result = _validate_against_dialogues(persona, src_dialogues)
            result["_sample_size"] = len(src_dialogues)
            result["_confidence"] = _confidence_level(len(src_dialogues))
            source_results[src] = result

    # 检测切片间不一致
    slice_inconsistencies = _detect_slice_inconsistencies(
        global_result, phase_results, interlocutor_results, situation_results
    )

    # 生成 Persona 修改建议
    recommendations = _generate_recommendations(
        global_result, phase_results, interlocutor_results, situation_results, source_results, slice_inconsistencies
    )

    # 构建切片质量概览
    slice_quality = _build_slice_quality_overview(
        phase_results, interlocutor_results, situation_results, source_results
    )

    # 全局总分融合独立扩展维度（对话指纹 / 关系图谱语气），切片仍按六层规则评估避免小样本噪声
    extended = _build_extended_checks(
        persona,
        all_dialogues,
        Path(context_path).parent,
        context_relations=context.get("annotated_relations")
        if isinstance(context.get("annotated_relations"), list)
        else None,
    )
    global_layers = {
        "layer0": global_result["layer0_core_personality"],
        "layer1": global_result["layer1_identity"],
        "layer2": global_result["layer2_expression_style"],
        "layer3": global_result["layer3_values"],
        "layer4": global_result["layer4_relations"],
        "layer5": global_result["layer5_boundaries"],
    }
    for ext_key in ("style_consistency", "relationship_tone"):
        if ext_key in extended:
            global_layers[ext_key] = extended[ext_key]
    global_overall = _weighted_overall_score(global_layers)
    global_scored = _scored_layers(global_layers)
    global_result = {
        **global_result,
        "overall_score": round(global_overall, 1),
        "scored_layers": global_scored,
        "grade": (_score_to_grade(global_overall) if global_scored else "未评分 — 没有可自动验证的规则"),
    }

    return {
        "mode": "contextual",
        "overall_score": global_result["overall_score"],
        "grade": global_result["grade"],
        "dialogue_count": len(all_dialogues),
        "global": global_result,
        "by_phase": phase_results,
        "by_interlocutor": interlocutor_results,
        "by_situation": situation_results,
        "by_source": source_results,
        "slice_inconsistencies": slice_inconsistencies,
        "recommendations": recommendations,
        "slice_quality": slice_quality,
        "phases_tested": list(phase_results.keys()),
        "interlocutors_tested": list(interlocutor_results.keys()),
        "situations_tested": list(situation_results.keys()),
        "sources_tested": list(source_results.keys()),
        "extended_checks": extended,
    }


def _validate_against_dialogues(persona: dict, dialogues: list[str]) -> dict:
    """对一组对话执行完整验证"""
    layer0_result = validate_layer0(dialogues, persona["layer0_rules"])
    layer1_result = validate_layer1_identity(dialogues, persona["layer1_identity"])
    layer2_result = validate_layer2_style(dialogues, persona["layer2_style"])
    layer3_result = validate_layer3_values(dialogues, persona["layer3_values"])
    layer4_result = validate_layer4_relations(dialogues, persona["layer4_relations"])
    layer5_result = validate_layer5_taboos(dialogues, persona["layer5_taboos"])

    layers = {
        "layer0": layer0_result,
        "layer1": layer1_result,
        "layer2": layer2_result,
        "layer3": layer3_result,
        "layer4": layer4_result,
        "layer5": layer5_result,
    }
    overall_score = _weighted_overall_score(layers)
    scored_layers = _scored_layers(layers)

    return {
        "overall_score": round(overall_score, 1),
        "layer0_core_personality": layer0_result,
        "layer1_identity": layer1_result,
        "layer2_expression_style": layer2_result,
        "layer3_values": layer3_result,
        "layer4_relations": layer4_result,
        "layer5_boundaries": layer5_result,
        "dialogue_count": len(dialogues),
        "scored_layers": scored_layers,
        "grade": (_score_to_grade(overall_score) if scored_layers else "未评分 — 没有可自动验证的规则"),
    }


def _detect_slice_inconsistencies(
    global_result: dict,
    phase_results: dict[str, dict],
    interlocutor_results: dict[str, dict],
    situation_results: dict[str, dict] | None = None,
) -> list[dict]:
    """
    检测切片间不一致：某规则在某切片违反但其他切片通过

    这类不一致通常意味着 Persona 规则过于绝对，
    需要添加场景条件或时期条件。

    支持四种切片维度：phase、interlocutor、situation、source
    """
    inconsistencies: list[dict[str, Any]] = []

    # ── Phase 维度 ──
    # 收集每条规则在各切片中的违反情况
    # key = rule_text[:80], value = {phase: violation_count}
    rule_violation_map: dict[str, dict[str, int]] = {}

    for phase, result in phase_results.items():
        for v in result.get("layer0_core_personality", {}).get("violations", []):
            rule_key = v.get("rule", "")[:80]
            rule_violation_map.setdefault(rule_key, {})[phase] = v.get("violation_count", 0)

    # 找出只在部分时期违反的规则
    for rule_key, phase_violations in rule_violation_map.items():
        phases_with_violation = list(phase_violations.keys())
        all_phases = list(phase_results.keys())
        phases_without = [p for p in all_phases if p not in phases_with_violation]

        if phases_without and len(phases_with_violation) < len(all_phases):
            inconsistencies.append(
                {
                    "type": "phase_specific_violation",
                    "dimension": "phase",
                    "rule": rule_key,
                    "description": f"规则在{', '.join(phases_with_violation)}时期被违反，但在{', '.join(phases_without)}时期未违反——可能是时期特有的行为，Persona 需要添加条件",  # noqa: E501  (中文消息折行破坏可读性)
                    "violated_phases": phases_with_violation,
                    "clean_phases": phases_without,
                }
            )

    # ── Interlocutor 维度 ──
    if len(interlocutor_results) >= 2:
        scores = {person: result.get("overall_score", 0) for person, result in interlocutor_results.items()}
        if scores:
            max_score = max(scores.values())
            min_score = min(scores.values())
            if max_score - min_score > 20:
                inconsistencies.append(
                    {
                        "type": "interlocutor_score_gap",
                        "dimension": "interlocutor",
                        "description": f"不同对话对象的验证分数差距较大（{min_score} vs {max_score}），Persona 可能需要为不同对象添加差异化规则",  # noqa: E501  (中文消息折行破坏可读性)
                        "scores": scores,
                    }
                )

    # ── Situation 维度 ──
    if situation_results and len(situation_results) >= 2:
        sit_scores = {sit: result.get("overall_score", 0) for sit, result in situation_results.items()}
        if sit_scores:
            max_sit = max(sit_scores.values())
            min_sit = min(sit_scores.values())
            if max_sit - min_sit > 25:
                inconsistencies.append(
                    {
                        "type": "situation_score_gap",
                        "dimension": "situation",
                        "description": f"不同场景类型的验证分数差距较大（{min_sit} vs {max_sit}），Persona 可能需要为不同场景添加条件规则",  # noqa: E501  (中文消息折行破坏可读性)
                        "scores": sit_scores,
                    }
                )

        # 检测 confront 场景中的特定违规
        confront_result = situation_results.get("confront")
        casual_result = situation_results.get("casual")
        if confront_result and casual_result:
            confront_violations = {
                v.get("rule", "")[:80] for v in confront_result.get("layer0_core_personality", {}).get("violations", [])
            }
            casual_violations = {
                v.get("rule", "")[:80] for v in casual_result.get("layer0_core_personality", {}).get("violations", [])
            }
            confront_only = confront_violations - casual_violations
            if confront_only:
                inconsistencies.append(
                    {
                        "type": "situation_specific_violation",
                        "dimension": "situation",
                        "description": "规则仅在 confront 场景下被违反，可能是战斗状态下的合理行为偏差，Persona 应允许条件例外",  # noqa: E501  (中文消息折行破坏可读性)
                        "confront_only_violations": list(confront_only)[:5],
                    }
                )

    return inconsistencies


def _confidence_level(sample_size: int) -> str:
    """根据样本量给出置信度评级"""
    if sample_size >= 20:
        return "high"
    elif sample_size >= 10:
        return "medium"
    elif sample_size >= 3:
        return "low"
    else:
        return "very_low"


def _generate_recommendations(
    global_result: dict,
    phase_results: dict[str, dict],
    interlocutor_results: dict[str, dict],
    situation_results: dict[str, dict],
    source_results: dict[str, dict],
    inconsistencies: list[dict],
) -> list[dict]:
    """
    基于验证结果和不一致性，生成具体的 Persona 修改建议
    """
    recommendations = []

    # ── 基于全局评分的建议 ──
    overall = global_result.get("overall_score", 0)
    if overall < 60:
        recommendations.append(
            {
                "priority": "high",
                "target": "global",
                "issue": f"全局一致性评分仅为 {overall}，Persona 严重偏离角色实际表现",
                "suggestion": "建议重新审视 Layer 0 核心规则，确保规则与角色对话数据一致",
            }
        )
    elif overall < 75:
        recommendations.append(
            {
                "priority": "medium",
                "target": "global",
                "issue": f"全局一致性评分 {overall}，存在部分违反",
                "suggestion": "检查 layer0_violations 中标记的规则，考虑添加条件或放宽绝对性表述",
            }
        )

    # ── 基于不一致性的建议 ──
    for inc in inconsistencies:
        inc_type = inc.get("type", "")

        if inc_type == "phase_specific_violation":
            rule = inc.get("rule", "未知规则")
            violated = inc.get("violated_phases", [])
            recommendations.append(
                {
                    "priority": "medium",
                    "target": "Layer 0",
                    "issue": inc.get("description", ""),
                    "suggestion": f"为规则「{rule}」添加时期条件：在 {', '.join(violated)} 时期，此规则可以有例外或不同表现",  # noqa: E501  (中文消息折行破坏可读性)
                }
            )

        elif inc_type == "interlocutor_score_gap":
            scores = inc.get("scores", {})
            recommendations.append(
                {
                    "priority": "medium",
                    "target": "Layer 2-3",
                    "issue": inc.get("description", ""),
                    "suggestion": (
                        f"考虑在 Layer 2 或 Layer 3 中添加针对不同对话对象的表达差异规则，当前分数差异：{scores}"
                    ),
                }
            )

        elif inc_type == "situation_score_gap":
            scores = inc.get("scores", {})
            recommendations.append(
                {
                    "priority": "medium",
                    "target": "Layer 0-2",
                    "issue": inc.get("description", ""),
                    "suggestion": f"考虑为不同场景类型（confront/casual/comfort）添加条件规则，当前分数差异：{scores}",
                }
            )

        elif inc_type == "situation_specific_violation":
            violations = inc.get("confront_only_violations", [])
            recommendations.append(
                {
                    "priority": "low",
                    "target": "Layer 0",
                    "issue": inc.get("description", ""),
                    "suggestion": f"为 confront 场景添加例外条款，允许在战斗/对抗情境下的合理偏差。涉及规则：{violations[:3]}",  # noqa: E501  (中文消息折行破坏可读性)
                }
            )

    # ── 数据源差异建议 ──
    if len(source_results) >= 2:
        source_scores = {src: result.get("overall_score", 0) for src, result in source_results.items()}
        if source_scores:
            max_src = max(source_scores.values())
            min_src = min(source_scores.values())
            if max_src - min_src > 15:
                lower_src = min(source_scores, key=lambda k: source_scores[k])
                recommendations.append(
                    {
                        "priority": "low",
                        "target": "data_quality",
                        "issue": f"数据源一致性差异：{source_scores}",
                        "suggestion": f"{lower_src} 数据源的一致性较低，可能是因为该来源对话场景较单一。建议补充更多样化的{lower_src}数据",  # noqa: E501  (中文消息折行破坏可读性)
                    }
                )

    # ── 低置信度切片警告 ──
    low_confidence_slices = []
    for phase, result in phase_results.items():
        if result.get("_confidence") in ("low", "very_low"):
            low_confidence_slices.append(f"phase:{phase}(n={result.get('_sample_size', 0)})")
    for person, result in interlocutor_results.items():
        if result.get("_confidence") in ("low", "very_low"):
            low_confidence_slices.append(f"interlocutor:{person}(n={result.get('_sample_size', 0)})")

    if low_confidence_slices:
        recommendations.append(
            {
                "priority": "info",
                "target": "data_coverage",
                "issue": f"以下切片样本量不足，验证结果可靠性有限：{', '.join(low_confidence_slices)}",
                "suggestion": "补充更多对话数据以提高切片验证的置信度",
            }
        )

    return recommendations


def _build_slice_quality_overview(
    phase_results: dict[str, dict],
    interlocutor_results: dict[str, dict],
    situation_results: dict[str, dict],
    source_results: dict[str, dict],
) -> dict:
    """构建切片质量概览，展示各维度的覆盖情况和评分"""
    overview: dict[str, Any] = {
        "phase": {
            name: {
                "score": result.get("overall_score", 0),
                "grade": result.get("grade", ""),
                "sample_size": result.get("_sample_size", 0),
                "confidence": result.get("_confidence", "unknown"),
            }
            for name, result in phase_results.items()
        },
        "interlocutor": {
            name: {
                "score": result.get("overall_score", 0),
                "grade": result.get("grade", ""),
                "sample_size": result.get("_sample_size", 0),
                "confidence": result.get("_confidence", "unknown"),
            }
            for name, result in interlocutor_results.items()
        },
        "situation": {
            name: {
                "score": result.get("overall_score", 0),
                "grade": result.get("grade", ""),
                "sample_size": result.get("_sample_size", 0),
                "confidence": result.get("_confidence", "unknown"),
            }
            for name, result in situation_results.items()
        },
        "source": {
            name: {
                "score": result.get("overall_score", 0),
                "grade": result.get("grade", ""),
                "sample_size": result.get("_sample_size", 0),
                "confidence": result.get("_confidence", "unknown"),
            }
            for name, result in source_results.items()
        },
    }

    # 维度覆盖统计
    total_slices = len(phase_results) + len(interlocutor_results) + len(situation_results) + len(source_results)
    high_conf = sum(
        1
        for results in [phase_results, interlocutor_results, situation_results, source_results]
        for r in results.values()
        if r.get("_confidence") == "high"
    )

    # 覆盖率：有数据切片的维度数 / 总维度数
    # 有数据的维度（至少1个切片）计为已覆盖
    covered_dims = sum(
        1 for d in [phase_results, interlocutor_results, situation_results, source_results] if len(d) >= 1
    )

    overview["meta"] = {
        "total_slices": total_slices,
        "high_confidence_slices": high_conf,
        "covered_dimensions": covered_dims,
        "total_dimensions": 4,
        "coverage_pct": round(covered_dims / 4 * 100),
    }

    return overview


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="Persona 一致性验证器 — 用角色实际对话验证 Persona 的准确度（支持多切片验证）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 传统模式
  python persona_validator.py --persona ./persona.md --dialogues ./lines.txt
  python persona_validator.py --persona ./persona.md --dialogues ./voices.json --format prts-json

  # 语境化模式（多切片验证）
  python persona_validator.py --persona ./persona.md --context-json operators/te-lei-xi-ya/context.json
        """,
    )

    # 传统模式参数
    parser.add_argument("--persona", required=True, help="persona.md 文件路径")
    parser.add_argument("--dialogues", help="对话数据文件路径（传统模式）")
    parser.add_argument("--format", choices=["plain", "prts-json", "csv"], default="plain", help="对话格式")

    # 语境化模式参数
    parser.add_argument("--context-json", help="context.json 路径（语境化模式，替代 --dialogues）")

    parser.add_argument("--output", help="输出文件路径（默认 stdout）")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：无可自动评分的规则或总分低于 60（D 级）时以退出码 1 结束",
    )

    args = parser.parse_args()

    if not args.dialogues and not args.context_json:
        cli.fail_usage("请指定 --dialogues（传统模式）或 --context-json（语境化模式）")

    # 先确认必需输入可读，避免在解析完 persona 后才因路径写错而抛 traceback
    cli.require_input_file(args.persona, "persona.md")

    if args.context_json:
        # 预校验：让路径写错 / 文件损坏得到一条可读错误（退出码 2），而不是抛裸 traceback
        cli.load_input_json(args.context_json)
        result = validate_with_context(args.persona, args.context_json)
    else:
        cli.require_input_file(args.dialogues, "对话数据文件")
        if args.format == "prts-json":
            # 预校验 JSON 且要求顶层为对象（非法 JSON 退出码 2，中文 stderr 可读无 traceback）
            cli.load_input_json(args.dialogues)
        result = validate(args.persona, args.dialogues, args.format)

    text = json.dumps(result, ensure_ascii=False, indent=2)

    # 运行期数据无效（如无可用对话）：退出码 1（不是 0！），且不覆盖已有 --output 文件
    if result.get("error"):
        cli.safe_print(text)
        print(f"错误：{result['error']}", file=sys.stderr)
        sys.exit(cli.EXIT_FAILURE)

    if args.output:
        atomic_write_text(args.output, text)
        print(f"验证报告已写入 {args.output}", file=sys.stderr)
    else:
        cli.safe_print(text)

    if args.strict:
        scored = result.get("scored_layers")
        if scored is None and isinstance(result.get("global"), dict):
            scored = result["global"].get("scored_layers")
        try:
            score = float(result.get("overall_score") or 0)
        except (TypeError, ValueError):
            score = 0.0
        if not math.isfinite(score):
            score = 0.0
        if not scored:
            print("错误：严格模式下没有可自动评分的 Persona 规则，不能判为验证通过", file=sys.stderr)
            sys.exit(cli.EXIT_FAILURE)
        if score < 60.0:
            print(f"错误：严格模式下 Persona 一致性总分 {score} < 60（D 级，严重不一致）", file=sys.stderr)
            sys.exit(cli.EXIT_FAILURE)


if __name__ == "__main__":
    main()
