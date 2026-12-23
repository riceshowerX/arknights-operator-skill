#!/usr/bin/env python3
"""
设定交叉验证器 —— 从多个来源交叉验证角色设定，标注矛盾和可信度

这是 arknights-operator-skill 的核心差异化工具之一：
游戏角色的设定常有社区误解或翻译差异，本工具通过多来源交叉验证，
标注哪些设定有可靠依据、哪些存在矛盾。

用法:
    # 从多个知识库文件交叉验证
    python canon_checker.py --sources ./knowledge1.md ./knowledge2.md

    # 从知识库 + Wiki 数据验证
    python canon_checker.py --sources ./knowledge.md --wiki-data ./prts_data.json

    # 使用自定义误解库
    python canon_checker.py --sources ./knowledge.md --misconceptions ./misconceptions.json

输出:
    JSON 格式的验证报告，包含每个设定项的来源、一致性和可信度
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中，支持从任意位置运行
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import assets
import cli
from shared_utils import analyze_regex_safety, atomic_write_text, read_text_utf8, setup_logging

logger = setup_logging("canon_checker")

# ──────────────────────────────────────────────
# 正则安全：防止 ReDoS 攻击（统一实现位于 shared_utils.analyze_regex_safety）
# ──────────────────────────────────────────────
# v3.5 起，AST 级 ReDoS 检测的单一来源为 shared_utils.analyze_regex_safety。
# 此处保留 _validate_regex_safety 接口（严格抛 ValueError）供 canon_checker
# 内部及既有测试使用；_ast_level_check 作为兼容别名转发到统一实现。


def _ast_level_check(pattern: str) -> list[str]:
    """AST 级 ReDoS 风险检测（兼容别名，转发到 shared_utils.analyze_regex_safety）。

    保留此函数以兼容既有调用方与测试。
    """
    issues_found: list[str] = analyze_regex_safety(pattern)
    return issues_found


def _validate_regex_safety(pattern: str, source_id: str = "") -> None:
    """验证正则表达式的安全性，防止 ReDoS 攻击。

    委托 shared_utils.analyze_regex_safety 做统一检测
    （AST 级嵌套量词/重叠分支 + 长度限制 + 危险模式补充）。

    Args:
        pattern: 正则表达式字符串
        source_id: 来源标识（用于错误消息）

    Raises:
        ValueError: 正则不安全
    """
    risks = analyze_regex_safety(pattern)
    if risks:
        joined = "; ".join(risks)
        raise ValueError(f"正则包含 ReDoS 风险 [{source_id}]: {joined} — {pattern[:80]}")


def _validate_all_patterns_safety(check_patterns: list, exclude_patterns: list, source_id: str) -> None:
    """同时验证 check_patterns 和 exclude_patterns 的正则安全性。

    Args:
        check_patterns: 检测模式列表（字符串或 dict）
        exclude_patterns: 排除模式列表（字符串）
        source_id: 来源标识

    Raises:
        ValueError: 任一正则不安全
    """
    for p in check_patterns:
        if isinstance(p, str):
            _validate_regex_safety(p, source_id)
        elif isinstance(p, dict) and "pattern" in p:
            _validate_regex_safety(p["pattern"], source_id)

    for p in exclude_patterns:
        if isinstance(p, str):
            _validate_regex_safety(p, f"{source_id}:exclude")


# ──────────────────────────────────────────────
# 误解库加载与通用检测模式
# ──────────────────────────────────────────────

# 内置误解库（作为 fallback，优先从资产目录的 misconceptions.json 加载）
BUILTIN_MISCONCEPTIONS: list[dict] = []

# 通用误解检测模式（适用于所有角色）
GENERIC_MISCONCEPTION_PATTERNS = [
    {
        "id": "G001",
        "category": "阵营混淆",
        "description": "检测角色是否被错误地归入不相关的阵营",
        "check_patterns": [
            {
                "pattern": r"(?:是|成为|担任|作为|身为|被称为)(整合运动|深池|莱茵生命|喀兰贸易).{0,10}(创始人|领袖|首领|核心成员)",  # noqa: E501
                "warning": "请确认该角色是否确实属于此阵营",
            },
        ],
        "exclude_patterns": [],
    },
    {
        "id": "G002",
        "category": "关系误判",
        "description": "检测角色关系是否被过度简化或错误描述",
        "check_patterns": [
            {
                "pattern": r"(纯粹|完全|绝对是).{0,5}(恶人|坏人|反派|敌人)",
                "warning": "角色关系可能被过度简化",
            },
            {
                "pattern": r"(恋人|情侣|夫妻|爱人).{0,5}(但|然而|其实)",
                "warning": "可能存在关系误判或同人创作混淆",
            },
        ],
        "exclude_patterns": [
            r"并非.{0,5}(纯粹|完全)",
            r"不是.{0,5}(恶人|坏人|反派)",
        ],
    },
    {
        "id": "G003",
        "category": "时间线错乱",
        "description": "检测事件时间顺序是否被混淆",
        "check_patterns": [
            {
                "pattern": r"(巴别塔|罗德岛).{0,10}(之前|以前|成立前).{0,10}(整合运动|深池)",
                "warning": "组织时间线可能被混淆",
            },
        ],
        "exclude_patterns": [],
    },
]


def _normalize_misconception_item(item: Any, default_id: str = "unknown") -> dict | None:
    """归一化单条误解定义（内置库与自定义库共用，消除重复代码漂移）。

    - ``check_patterns`` 兼容单字符串（自动包成单元素列表，避免 ``for p in str`` 逐字符拆成正则）
      或列表；元素支持非空字符串或含非空 ``pattern`` 字符串的 dict，其余忽略。
    - ``exclude_patterns`` 统一归一化为**纯字符串列表**（兼容单字符串 / 字符串数组 /
      ``[{"pattern": ...}]`` 数组），避免单字符串被逐字遍历导致排除失效或 dict 使 ``re.search`` 崩溃。
    - 对归一化后的两类模式统一跑正则安全检查（非法正则或 ReDoS 风险抛 ``ValueError`` 由调用方跳过）。
    """
    if not isinstance(item, dict) or item.get("id") is None:
        return None
    item_id = str(item["id"]).strip() or default_id

    raw_patterns = item.get("check_patterns", [])
    if isinstance(raw_patterns, str):
        raw_patterns = [raw_patterns]
    elif not isinstance(raw_patterns, list):
        raw_patterns = []
    norm_patterns: list[dict[str, str]] = []
    for p in raw_patterns:
        if isinstance(p, str) and p:
            norm_patterns.append({"pattern": p, "warning": f"匹配到误解模式: {p}"})
        elif isinstance(p, dict) and isinstance(p.get("pattern"), str) and p["pattern"]:
            raw_warn = p.get("warning")
            warn = raw_warn if isinstance(raw_warn, str) and raw_warn else f"匹配到误解模式: {p['pattern']}"
            norm_patterns.append({"pattern": p["pattern"], "warning": warn})

    raw_excludes = item.get("exclude_patterns", [])
    if isinstance(raw_excludes, str):
        raw_excludes = [raw_excludes]
    elif not isinstance(raw_excludes, list):
        raw_excludes = []
    norm_excludes: list[str] = []
    for ep in raw_excludes:
        cand = ep.get("pattern") if isinstance(ep, dict) else ep
        if isinstance(cand, str) and cand and cand not in norm_excludes:
            norm_excludes.append(cand)

    _validate_all_patterns_safety(norm_patterns, norm_excludes, item_id)

    return {
        "id": item_id,
        "wrong": str(item.get("wrong") or ""),
        "correct": str(item.get("correct") or ""),
        "check_patterns": norm_patterns,
        "exclude_patterns": norm_excludes,
    }


def _load_builtin_misconceptions() -> list[dict]:
    """从资产目录的 misconceptions.json 加载内置误解库，失败则返回空列表"""
    json_path = assets.data_file("misconceptions.json")

    # 读 + 解析（失败回退空列表）统一走 assets.load_json_or
    raw = assets.load_json_or(json_path, None, kind="内置误解库")
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.warning("内置误解库格式错误（应为 JSON 数组）%s，忽略", json_path)
        return []

    result = []
    for item in raw:
        try:
            normalized = _normalize_misconception_item(item, default_id="builtin")
        except ValueError as e:
            logger.warning("内置误解项正则不安全，已跳过: %s", e)
            continue
        if normalized is not None:
            result.append(normalized)
    return result


# 初始化时加载
BUILTIN_MISCONCEPTIONS = _load_builtin_misconceptions()


def load_misconceptions(filepath: str | None = None) -> list[dict]:
    """
    加载误解库

    支持从外部 JSON 文件加载自定义误解库，
    格式与 BUILTIN_MISCONCEPTIONS 相同，但 check_patterns
    可以是字符串数组（旧格式）或对象数组（新格式）

    外部文件格式:
    [
        {
            "id": "M005",
            "wrong": "描述",
            "correct": "正确版本",
            "check_patterns": ["正则1", "正则2"]
            // 或 "check_patterns": [{"pattern": "正则", "warning": "警告文字"}]
        }
    ]
    """
    if not filepath:
        return BUILTIN_MISCONCEPTIONS

    path = Path(filepath)
    if not path.exists():
        print(f"警告：误解库文件不存在 {filepath}，使用内置误解库", file=sys.stderr)
        return BUILTIN_MISCONCEPTIONS

    try:
        custom = json.loads(read_text_utf8(path))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        print(f"警告：误解库文件格式错误 {filepath}：{e}，使用内置误解库", file=sys.stderr)
        return BUILTIN_MISCONCEPTIONS

    if not isinstance(custom, list):
        print(f"警告：误解库文件应为 JSON 数组 {filepath}，使用内置误解库", file=sys.stderr)
        return BUILTIN_MISCONCEPTIONS

    # 归一化格式：字符串 → 对象；排除词统一为字符串列表；正则安全校验
    normalized = []
    for item in custom:
        try:
            norm_item = _normalize_misconception_item(item, default_id="custom")
        except ValueError as e:
            item_id = item.get("id") if isinstance(item, dict) else "?"
            print(f"警告：误解项 {item_id} 的正则不安全，已跳过: {e}", file=sys.stderr)
            continue
        if norm_item is not None:
            normalized.append(norm_item)

    # 合并：内置 + 自定义
    builtin_ids = {m["id"] for m in BUILTIN_MISCONCEPTIONS}
    extra = [m for m in normalized if m["id"] not in builtin_ids]
    overridden = {m["id"]: m for m in normalized if m["id"] in builtin_ids}

    result = []
    for m in BUILTIN_MISCONCEPTIONS:
        if m["id"] in overridden:
            result.append(overridden[m["id"]])
        else:
            result.append(m)
    result.extend(extra)

    return result


# ──────────────────────────────────────────────
# 设定提取
# ──────────────────────────────────────────────

# 关注的设定字段及其提取模式
CANON_FIELDS = {
    "race": {
        "label": "种族",
        "patterns": [
            # 容忍 markdown 强调：**种族**: 萨卡兹
            r"种族[*_\s]*[：:][*_\s]*(萨卡兹|卡特斯|佩洛|鲁珀|菲林|瓦伊凡|鬼|德拉克|里拉|黎博利|龙|沃尔珀|阿达克利斯|安努拉|埃德菲尔|菲尼克斯|未知)(?:\s|混血|[，,\n。]|$)",
            r"(?:是|身为)(萨卡兹|卡特斯|佩洛|鲁珀|菲林|瓦伊凡|鬼|德拉克|里拉|黎博利|龙|沃尔珀|未知)",
        ],
    },
    "faction": {
        "label": "阵营",
        "patterns": [
            # 取整行（如「巴别塔（前）→ 整合运动（前）→ 罗德岛」），不拆成互相矛盾的片段
            r"阵营[*_\s]*[：:][*_\s]*([^\n]{1,48})",
            # 只认明确的归属表述，避免把「整合运动领袖塔露拉」这类描述其他角色的
            # 句子误判为当前角色的阵营声明
            r"(?:曾加入|加入过|加入了|隶属于|属于)(巴别塔|罗德岛|整合运动|龙门近卫局|卡兹戴尔|莱茵生命|喀兰贸易|维多利亚|深池|谢拉格|乌萨斯|炎国|东国|叙拉古|伊比利亚|萨米)",
        ],
    },
    "identity": {
        "label": "身份",
        "patterns": [
            r"身份[*_\s]*[：:][*_\s]*([^\n,，。]{2,30})",
            r"是([^\n,，。]*?(?:魔王|领袖|摄政王|干员|创始人|指挥官|战士|学者|公爵|骑士|医生|猎人))(?:[，,\n。]|$)",
        ],
    },
    "mbti": {
        "label": "MBTI",
        "patterns": [
            r"MBTI[*_\s]*[：:]?\s*\**\s*([A-Z]{4})",
            r"(INFJ|INTJ|INFP|ENFP|ENTJ|ISTJ|ISFJ|ESFJ|ESTJ|ESTP|ESFP|ISTP|ISFP|ENTP|INTP)",
        ],
    },
}


# 误解误报抑制用的否定词表（单一来源）。
# 背景：`check_misconceptions` 与 `check_generic_misconceptions` 做的是同一件事
# ——「匹配点附近若在纠正误解，就不报警」——却各自维护了一份词表：前者 8 项
# （含「不等于」「不同于」）、后者 6 项。同样的文本因此在两条路径上判定不一致
# （含「不等于」的句子能抑制角色误解告警，却抑制不了通用模式告警）。
# 现统一为本表，两条路径判定一致。
_NEGATION_CUES: tuple[str, ...] = (
    "不是",
    "并非",
    "并不",
    "没有",
    "错误",
    "误解",
    "不等于",
    "不同于",
)


def _is_negation_context(text: str) -> bool:
    """文本是否处在「纠正误解」的语境（用于抑制误报）"""
    return any(cue in text for cue in _NEGATION_CUES)


def extract_canon_claims(text: str, source_label: str) -> list[dict]:
    """
    从文本中提取设定声明

    返回: [{"field": "race", "value": "萨卡兹", "source": "xxx", "context": "xxx"}, ...]
    """
    claims = []

    for field, config in CANON_FIELDS.items():
        for pattern in config["patterns"]:
            for match in re.finditer(pattern, text):
                value = (match.group(1) if match.lastindex else match.group(0)).strip()
                # 去掉 markdown 加粗/斜体标记与行尾标点
                value = value.strip("*_` ").rstrip("。；;，,")
                if value and len(value) < 50:
                    # 提取上下文
                    start = max(0, match.start() - 30)
                    end = min(len(text), match.end() + 30)
                    context = text[start:end].strip()

                    claims.append(
                        {
                            "field": field,
                            "field_label": config["label"],
                            "value": value,
                            "source": source_label,
                            "context": context,
                        }
                    )

    # 去重：同一字段同一值同一来源只保留一条
    seen = set()
    deduped = []
    for c in claims:
        key = (c["field"], c["value"], c["source"])
        if key not in seen:
            seen.add(key)
            deduped.append(c)

    return deduped


def check_misconceptions(
    text: str,
    source_label: str,
    misconceptions: list[dict] | None = None,
) -> list[dict]:
    """
    检查文本中是否包含已知误解

    改进：
    - 支持 exclude_patterns：如果匹配到排除模式，说明文本正在纠正误解，不应报警
    - 上下文验证：检查匹配位置前后是否有否定词，避免将"纠正误解"判定为"含有误解"

    返回: [{"misconception_id": "M001", "matched_pattern": "...", "warning": "...", "source": "xxx"}, ...]
    """
    text = text if isinstance(text, str) else str(text or "")
    if misconceptions is None:
        misconceptions = BUILTIN_MISCONCEPTIONS
    if not isinstance(misconceptions, list):
        return []

    warnings = []

    for m in misconceptions:
        if not isinstance(m, dict):
            continue
        raw_patterns = m.get("check_patterns")
        if isinstance(raw_patterns, str):
            raw_patterns = [{"pattern": raw_patterns, "warning": f"匹配到误解模式: {raw_patterns}"}]
        if not isinstance(raw_patterns, list):
            continue
        raw_excludes = m.get("exclude_patterns") or []
        if isinstance(raw_excludes, str):
            raw_excludes = [raw_excludes]
        if not isinstance(raw_excludes, list):
            raw_excludes = []

        for cp in raw_patterns:
            pattern = cp.get("pattern") if isinstance(cp, dict) else cp
            if not isinstance(pattern, str) or not pattern:
                continue
            warning_text = cp.get("warning", "") if isinstance(cp, dict) else f"匹配到误解模式: {pattern}"
            if not isinstance(warning_text, str):
                warning_text = f"匹配到误解模式: {pattern}"

            try:
                match = re.search(pattern, text)
            except (re.error, TypeError, ValueError):
                continue
            if not match:
                continue

            # excluded 必须在每个匹配模式内部独立重置：
            # 否则第 1 个模式被排除后残留的 True 会误跳过同一误区的后续模式（漏报）
            excluded = False

            # 在匹配点附近检查排除模式（±200 字符上下文）
            ctx_start = max(0, match.start() - 200)
            ctx_end = min(len(text), match.end() + 200)
            surrounding_text = text[ctx_start:ctx_end]

            for exc_pat in raw_excludes:
                if isinstance(exc_pat, dict):
                    exc_pat = exc_pat.get("pattern")
                if not isinstance(exc_pat, str) or not exc_pat:
                    continue
                try:
                    exc_match = re.search(exc_pat, surrounding_text)
                except (re.error, TypeError, ValueError):
                    continue
                if exc_match:
                    excluded = True
                    break

            if excluded:
                continue

            # 二次验证：检查匹配位置前后是否有否定词
            start = max(0, match.start() - 40)
            end = min(len(text), match.end() + 40)
            surrounding = text[start:end]

            if _is_negation_context(surrounding):
                # 文本正在纠正误解，不报警
                continue

            warnings.append(
                {
                    "misconception_id": m["id"],
                    "wrong": m["wrong"],
                    "correct": m["correct"],
                    "matched_pattern": pattern,
                    "matched_text": match.group(0),
                    "warning": warning_text,
                    "source": source_label,
                }
            )

    return warnings


def check_generic_misconceptions(
    text: str,
    source_label: str,
    patterns: list[dict] | None = None,
) -> list[dict]:
    """
    通用误解检测 —— 适用于所有角色的通用模式检测

    检测类型：
    - 阵营混淆：角色被错误归入不相关阵营
    - 关系误判：角色关系被过度简化或错误描述
    - 时间线错乱：事件时间顺序被混淆

    返回: [{"pattern_id": "G001", "category": "阵营混淆", "warning": "...", "source": "xxx"}, ...]
    """
    if patterns is None:
        patterns = GENERIC_MISCONCEPTION_PATTERNS
    text = text if isinstance(text, str) else str(text or "")
    if not isinstance(patterns, list):
        return []

    warnings = []

    for p in patterns:
        if not isinstance(p, dict):
            continue
        raw_cps = p.get("check_patterns", [])
        if not isinstance(raw_cps, list):
            continue
        raw_excs = p.get("exclude_patterns") or []
        if isinstance(raw_excs, str):
            raw_excs = [raw_excs]
        if not isinstance(raw_excs, list):
            raw_excs = []
        for cp in raw_cps:
            pattern = cp.get("pattern") if isinstance(cp, dict) else cp
            if not isinstance(pattern, str) or not pattern:
                continue
            warning_text = cp.get("warning", "") if isinstance(cp, dict) else f"匹配到通用模式: {pattern}"
            if not isinstance(warning_text, str):
                warning_text = f"匹配到通用模式: {pattern}"

            try:
                match = re.search(pattern, text)
            except (re.error, TypeError, ValueError):
                continue
            if not match:
                continue

            # 检查排除模式
            excluded = False
            ctx_start = max(0, match.start() - 200)
            ctx_end = min(len(text), match.end() + 200)
            surrounding_text = text[ctx_start:ctx_end]

            for exc_pat in raw_excs:
                if isinstance(exc_pat, dict):
                    exc_pat = exc_pat.get("pattern")
                if not isinstance(exc_pat, str) or not exc_pat:
                    continue
                try:
                    exc_match = re.search(exc_pat, surrounding_text)
                except (re.error, TypeError, ValueError):
                    continue
                if exc_match:
                    excluded = True
                    break

            if excluded:
                continue

            # 否定词检测
            start = max(0, match.start() - 40)
            end = min(len(text), match.end() + 40)
            surrounding = text[start:end]
            if _is_negation_context(surrounding):
                continue

            warnings.append(
                {
                    "pattern_id": p["id"],
                    "category": p.get("category", "通用检测"),
                    "description": p.get("description", ""),
                    "matched_text": match.group(0),
                    "warning": warning_text,
                    "source": source_label,
                }
            )

    return warnings


def check_character_consistency(
    text: str,
    persona: dict | None = None,
) -> list[dict]:
    """
    角色一致性检查 —— 检测文本是否与角色设定一致

    基于 persona.md 中的 Layer 0 规则和 Layer 5 禁忌进行语义级检查：
    - 禁忌规则：如"不使用感叹号"、"不说粗话"
    - 情感一致性：如"从不表现出冷漠"

    Args:
        text: 待检查文本
        persona: 角色 persona 数据（从 persona.md 解析）

    返回: [{"type": "taboo_violation", "detail": "...", "severity": "warning"}, ...]
    """
    issues: list[dict] = []

    if not persona:
        return issues

    # 检查 Layer 5 禁忌
    taboos = persona.get("layer5_taboos", [])
    if isinstance(taboos, list):
        for taboo in taboos:
            if not isinstance(taboo, str):
                continue

            # 感叹号禁忌
            if "感叹号" in taboo or "！" in taboo:
                excl_count = text.count("！") + text.count("!")
                if excl_count > 0:
                    issues.append(
                        {
                            "type": "taboo_violation",
                            "rule": taboo,
                            "detail": f"文本包含 {excl_count} 个感叹号，违反禁忌",
                            "severity": "error",
                        }
                    )

            # 粗话禁忌
            if "粗话" in taboo or "脏话" in taboo:
                profanity_words = ["他妈", "操", "妈的", "靠", "卧槽", "草"]
                found = [w for w in profanity_words if w in text]
                if found:
                    issues.append(
                        {
                            "type": "taboo_violation",
                            "rule": taboo,
                            "detail": f"文本包含疑似粗话: {', '.join(found)}",
                            "severity": "error",
                        }
                    )

            # 冷漠禁忌
            if "冷漠" in taboo or "冷淡" in taboo:
                cold_words = ["无所谓", "随便", "不关我事", "与我无关", "懒得管"]
                found = [w for w in cold_words if w in text]
                if found:
                    issues.append(
                        {
                            "type": "consistency_warning",
                            "rule": taboo,
                            "detail": f"文本可能表现出冷漠: {', '.join(found)}",
                            "severity": "warning",
                        }
                    )

    # 检查 Layer 0 核心规则（parse_persona 产出键为 layer0_rules；兼容旧键/字符串形式）
    core_rules = persona.get("layer0_rules")
    if core_rules is None:
        core_rules = persona.get("layer0_core", [])
    if isinstance(core_rules, str):
        core_rules = [core_rules]
    if isinstance(core_rules, list):
        for rule in core_rules:
            if not isinstance(rule, str):
                continue

            # 检测与核心规则明显矛盾的表达
            if "温柔" in rule or "慈悲" in rule:
                harsh_words = ["去死", "滚", "废物", "垃圾", "杀了你"]
                found = [w for w in harsh_words if w in text]
                if found:
                    issues.append(
                        {
                            "type": "core_violation",
                            "rule": rule,
                            "detail": f"文本包含与核心规则矛盾的表达: {', '.join(found)}",
                            "severity": "error",
                        }
                    )

    return issues


# ──────────────────────────────────────────────
# 交叉验证
# ──────────────────────────────────────────────


def cross_validate(all_claims: list[dict]) -> list[dict]:
    """
    对同一字段的多来源声明进行交叉验证

    规则：
    - 所有来源一致 → confirmed
    - 存在不一致 → conflicted，标注各版本
    - 仅有一个来源 → unverified
    """
    # 按 field 分组（过滤非 dict、缺 field、非字符串 value 的脏声明，避免后续 KeyError/TypeError）
    if not isinstance(all_claims, list):
        return []
    field_claims = defaultdict(list)
    for claim in all_claims:
        if not isinstance(claim, dict):
            continue
        fld = claim.get("field")
        if not isinstance(fld, str) or not fld or not isinstance(claim.get("value"), str):
            continue
        clean_claim = dict(claim)
        clean_claim["source"] = str(claim.get("source") or "unknown")
        field_claims[fld].append(clean_claim)

    results = []

    # 阵营类声明常包含历史沿革（"巴别塔（前）→ 整合运动（前）→ 罗德岛"），
    # 不同来源写法不同但不一定矛盾：按阵营集合求交集判断是否相容。
    faction_tokens = [
        "巴别塔",
        "罗德岛",
        "整合运动",
        "龙门近卫局",
        "龙门",
        "卡兹戴尔",
        "莱茵生命",
        "喀兰贸易",
        "维多利亚",
        "深池",
        "谢拉格",
        "乌萨斯",
        "炎国",
        "东国",
        "叙拉古",
        "伊比利亚",
        "萨米",
    ]

    def _faction_set(value: str) -> set[str]:
        return {tok for tok in faction_tokens if tok in value}

    for field, claims in sorted(field_claims.items()):
        # 归一化值（去空格、统一标点）
        normalized_values: dict[str, list] = {}
        for c in claims:
            nv = c["value"].replace(" ", "").replace("（", "(").replace("）", ")")
            normalized_values.setdefault(nv, []).append(c)

        # 兼容手工构造 / 旧版声明：缺 field_label 时回退到 CANON_FIELDS 的中文标签
        field_label = str(claims[0].get("field_label") or CANON_FIELDS.get(field, {}).get("label", field))

        if field == "faction" and len(normalized_values) > 1:
            # 先按来源合并（同一来源的多句归属描述是补充关系），再跨来源求交集
            by_source: dict[str, set[str]] = {}
            for c in claims:
                by_source.setdefault(c["source"], set()).update(_faction_set(c["value"]))
            sets = [s for s in by_source.values() if s]
            common = set.intersection(*sets) if sets and len(sets) == len(by_source) else set()
            if common:
                ordered_tokens: list[str] = []
                for c in claims:
                    for tok in faction_tokens:
                        if tok in c["value"] and tok not in ordered_tokens:
                            ordered_tokens.append(tok)
                sources = sorted({c["source"] for c in claims})
                results.append(
                    {
                        "field": field,
                        "label": field_label,
                        "status": "confirmed" if len(sources) >= 2 else "unverified",
                        "value": "、".join(ordered_tokens),
                        "source_count": len(sources),
                        "sources": sources,
                        "confidence": "high" if len(sources) >= 2 else "medium",
                        "note": "多来源阵营声明存在交集，按相容处理（历史沿革表述差异）",
                    }
                )
                continue

        if len(normalized_values) == 1:
            # 所有来源一致（按去重后的独立来源数计，同一来源重复陈述不能自证为「多来源 high 置信」）
            value = list(normalized_values.keys())[0]
            sources = sorted({c["source"] for c in normalized_values[value]})
            results.append(
                {
                    "field": field,
                    "label": field_label,
                    "status": "confirmed",
                    "value": value,
                    "source_count": len(sources),
                    "sources": sources,
                    "confidence": "high" if len(sources) >= 2 else "medium",
                }
            )
        else:
            # 存在不一致
            versions = []
            for _nv, cs in normalized_values.items():
                cs_sources = sorted({c["source"] for c in cs})
                versions.append(
                    {
                        "value": cs[0]["value"],
                        "sources": cs_sources,
                        "source_count": len(cs_sources),
                    }
                )

            results.append(
                {
                    "field": field,
                    "label": field_label,
                    "status": "conflicted",
                    "versions": versions,
                    "confidence": "low",
                    "recommendation": "需要人工确认正确版本",
                }
            )

    # 标记仅有单一来源的字段
    for r in results:
        if r["status"] == "confirmed" and r.get("source_count", 0) == 1:
            r["status"] = "unverified"

    return results


# ──────────────────────────────────────────────
# 来源可信度评级
# ──────────────────────────────────────────────

SOURCE_RELIABILITY = {
    "prts_wiki": "high",
    "prts": "high",
    "game_text": "high",
    "official": "high",
    "community_research": "medium",
    "fan_work": "low",
}


def rate_source_reliability(source_label: str) -> str:
    """根据来源标签评估可信度

    未知来源返回 ``unknown`` 而不是 ``medium``：没有出处不等于「中等可信」，
    把未知判成 medium 会让无来源断言看起来已被验证过。
    """
    label_lower = str(source_label or "").lower()
    for key, reliability in SOURCE_RELIABILITY.items():
        if key in label_lower:
            return reliability
    return "unknown"


# ──────────────────────────────────────────────
# 文件读取
# ──────────────────────────────────────────────


def load_sources(filepaths: list[str], *, skip_missing: bool = False) -> list[tuple[str, str]]:
    """加载多个来源文件。

    默认遇到不存在或非普通文件的路径直接抛出 :class:`FileNotFoundError`，
    避免调用方漏传/写错路径时只拿到一半来源却继续产出「交叉验证通过」报告。
    确需容错跳过缺失文件的场景须显式传 ``skip_missing=True``（会打印警告）。
    """
    sources = []
    for fp in filepaths:
        path = Path(fp)
        if not path.is_file():
            if skip_missing:
                print(f"警告：文件不存在 {fp}，已跳过（skip_missing=True）", file=sys.stderr)
                continue
            raise FileNotFoundError(f"来源文件不存在或不是普通文件: {fp}")
        content = read_text_utf8(path)
        sources.append((content, path.name))
    return sources


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────


def main():
    cli.require_assets()

    parser = argparse.ArgumentParser(
        description="设定交叉验证器 — 多来源交叉验证角色设定，标注矛盾和可信度",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python canon_checker.py --sources ./knowledge.md ./other_source.md
  python canon_checker.py --sources ./knowledge.md --output validation.json
  python canon_checker.py --sources ./knowledge.md --misconceptions ./custom_misconceptions.json
        """,
    )

    parser.add_argument("--sources", nargs="+", required=True, help="来源文件路径（支持多个）")
    parser.add_argument("--output", help="输出文件路径（默认 stdout）")
    parser.add_argument("--misconceptions", help="自定义误解库 JSON 文件路径")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：存在跨来源冲突、误区警告、通用误解警告或角色一致性 error 时以退出码 1 结束（报告仍会写出）",
    )

    args = parser.parse_args()

    # 用户显式传入的 --sources 若含不存在或不可读的文件，必须明确报错（退出码 2），
    # 不能静默丢一半来源后继续出一份「看起来通过」的报告。
    # 此处预检为给出统一友好的 CLI 用法错误（退出码 2）；load_sources() 本身亦默认拒绝缺失文件。
    for fp in args.sources:
        cli.require_input_file(fp, f"来源文件（{fp}）")
    if args.misconceptions:
        cli.require_input_file(args.misconceptions, "自定义误解库文件")

    # 加载误解库
    misconceptions = load_misconceptions(args.misconceptions)

    sources = load_sources(args.sources)

    if not sources:
        print("错误：未找到任何有效来源文件", file=sys.stderr)
        sys.exit(cli.EXIT_FAILURE)

    # 提取所有声明
    all_claims = []
    all_warnings = []
    all_generic_warnings = []

    for content, source_label in sources:
        claims = extract_canon_claims(content, source_label)
        all_claims.extend(claims)

        warnings = check_misconceptions(content, source_label, misconceptions)
        all_warnings.extend(warnings)

        # 通用误解检测
        generic_warnings = check_generic_misconceptions(content, source_label)
        all_generic_warnings.extend(generic_warnings)

    # 交叉验证
    validated = cross_validate(all_claims)

    # 角色一致性检查：若来源里包含 persona.md，用其 Layer 0/5 规则检查其他来源文本
    consistency_issues: list[dict] = []
    persona_path = next((Path(fp) for fp in args.sources if "persona" in Path(fp).name.lower()), None)
    if persona_path is not None and persona_path.exists():
        persona_name = persona_path.name
        try:
            from persona_validator import parse_persona

            persona_data = parse_persona(str(persona_path))
            for content, label in sources:
                if label == persona_name:
                    continue
                for issue in check_character_consistency(content, persona_data):
                    issue_with_source = dict(issue)
                    issue_with_source["source"] = label
                    consistency_issues.append(issue_with_source)
        except Exception as e:  # noqa: BLE001 - 校验失败不应中断主报告
            logger.warning("角色一致性检查失败: %s", e)

    # 统计
    confirmed = sum(1 for v in validated if v["status"] == "confirmed")
    conflicted = sum(1 for v in validated if v["status"] == "conflicted")
    unverified = sum(1 for v in validated if v["status"] == "unverified")

    report = {
        "summary": {
            "source_count": len(sources),
            # total_claims 是「抽到的原始声明数」，同一字段多来源会合并成
            # 一条 validated 记录，因此 total_claims ≠ confirmed+conflicted+unverified。
            # 这里同时给出 validated_claims，避免读者把差额当成「漏判」。
            "total_claims": len(all_claims),
            "validated_claims": len(validated),
            "confirmed": confirmed,
            "conflicted": conflicted,
            "unverified": unverified,
            "misconception_warnings": len(all_warnings),
            "generic_warnings": len(all_generic_warnings),
            "character_consistency_issues": len(consistency_issues),
        },
        "validated_fields": validated,
        "misconception_warnings": all_warnings,
        "generic_pattern_warnings": all_generic_warnings,
        "character_consistency_issues": consistency_issues,
        "source_reliability": {label: rate_source_reliability(label) for _, label in sources},
    }

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        atomic_write_text(args.output, text)
        print(f"验证报告已写入 {args.output}", file=sys.stderr)
    else:
        cli.safe_print(text)

    if args.strict:
        error_consistency = sum(
            1 for iss in consistency_issues if isinstance(iss, dict) and iss.get("severity") == "error"
        )
        if conflicted > 0 or all_warnings or all_generic_warnings or error_consistency > 0:
            print(
                f"错误：严格模式校验未通过（conflicted={conflicted}，误区警告={len(all_warnings)}，"
                f"通用模式警告={len(all_generic_warnings)}，角色一致性 error={error_consistency}）",
                file=sys.stderr,
            )
            sys.exit(cli.EXIT_FAILURE)


if __name__ == "__main__":
    main()
