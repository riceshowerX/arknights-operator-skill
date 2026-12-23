#!/usr/bin/env python3
"""
话语行为分析器 — 从"她说了什么词"升级到"她用这句话做什么事"

这是还原度升级的核心组件之一。它不做主观描述，而是从角色实际对话中
分类话语行为（邀请/回避/质问/承诺/宽慰/克制等），然后输出
场景维度的行为分布和可执行的行为模式规则。

输入：context.json
输出：
  - 更新 context.json 的 speech_acts 字段
  - speech_act_profile.json（话语行为分布画像 + 行为模式）

用法：
    python3 speech_act_analyzer.py --context-json operators/te-lei-xi-ya/context.json
    python3 speech_act_analyzer.py --context-json context.json --output-profile profile.json
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import assets
import cli
from constants import ACT_TYPE_ALIASES, ACT_TYPE_LABELS
from shared_utils import atomic_write_json, setup_logging

logger = setup_logging("speech_act_analyzer")


# ──────────────────────────────────────────────
# 话语行为规则库
# ──────────────────────────────────────────────

# 每条规则：(正则, 行为类型, 置信度, 中文标签)
#
# 规则从资产目录的 speech_act_rules.json 加载（包内 tools/_data/，
# 仓库根 data/ 优先作为用户覆盖位）；文件不存在时使用以下内建默认值。

_SPEECH_ACT_RULES_BUILTIN = [
    # 邀请：用温和方式提出要求
    (r"(你|您)(愿意|想|要不要).{1,15}[吗？?]", "invite", 0.85, "邀请"),
    (r"我们一起.{1,10}", "invite", 0.9, "邀请"),
    (r"(不如|要不|让我们).{1,10}[吧。]", "invite", 0.8, "邀请"),
    (r"来吧", "invite", 0.7, "邀请"),
    # 回避：不正面回答
    # 匹配行末的省略号停顿（……、...、…），至少2个省略号字符或6个点
    (r".{0,8}(?:…{2,}|\.{6,})$", "evade", 0.75, "回避"),
    (r"^(?:…{2,}|\.{6,})", "evade", 0.7, "回避"),
    (r"你呢[？?]", "evade", 0.8, "回避"),
    (r"(也许|或许|大概|可能).{0,10}$", "evade", 0.7, "回避"),
    (r"我不知道.{0,5}$", "evade", 0.65, "回避"),
    # 质问：追问立场
    (r"为什么.{1,15}[？?]", "question", 0.8, "质问"),
    (r"你(觉得|认为|打算).{1,15}[？?]", "question", 0.75, "质问"),
    (r"(难道|岂).{1,15}[？?]", "question", 0.85, "质问"),
    # 承诺：明确表态
    (r"我(会|一定|绝不|将).{1,20}$", "commit", 0.85, "承诺"),
    (r"(一定|必定|绝对).{1,15}", "commit", 0.8, "承诺"),
    (r"请(相信|放心).{0,10}", "commit", 0.75, "承诺"),
    # 宽慰：减轻对方负担（合并原 console + soothe）
    (r"不是你的错", "comfort", 0.9, "宽慰"),
    (r"你不必.{1,15}", "comfort", 0.85, "宽慰"),
    (r"(已经足够|不要紧)", "comfort", 0.85, "宽慰"),
    (r"没关系(?!.{0,5}[。…])", "comfort", 0.8, "宽慰"),  # "没关系"后无句号/省略号 → 宽慰
    (r"我(理解|明白|知道你的).{0,10}", "comfort", 0.75, "宽慰"),
    (r"(好了|没事|别担心)", "comfort", 0.7, "安抚"),
    (r"(睡吧|休息吧)", "comfort", 0.75, "安抚"),
    # 克制：压抑情感
    (r"[悲伤痛苦遗憾].{0,5}[………]", "restrain", 0.8, "克制"),
    (r"我(知道|明白).{0,8}$", "restrain", 0.7, "克制"),
    (r"没关系.{0,5}[。…]", "restrain", 0.7, "克制"),  # "没关系。" → 克制（语气收敛）
    # 存在表达（合并原 affirm_presence + promise_remember + farewell）
    (r"我在", "presence", 0.9, "存在确认"),
    (r"我会记住", "presence", 0.85, "记忆承诺"),
    (r"再(见|会)[。…]?", "presence", 0.8, "告别"),
    (r"保重", "presence", 0.75, "告别"),
    # 命令/指令（与 tools/_data/speech_act_rules.json 保持一致，保证无资产文件时 9 种类型全覆盖）
    (r"^(?:走|跟上|过来|别动|住手|闭嘴|滚|站住|让开)(?:吧|了|啊)?[。！!]?$", "directive", 0.8, "命令"),
    (r"(?:立刻|马上|现在就)(?:去|执行|行动|出发)", "directive", 0.75, "命令"),
    # 威胁/挑衅
    (r"(?:你最好|别怪|否则|不然|后果自负|拭目以待|试试看|敢.{0,8}试试)", "threat", 0.75, "威胁"),
    (r"(?:数到(?:三|3)|最后通牒|投降的?机会|别怪我不客气)", "threat", 0.82, "威胁"),
    (r"(?:一个都(?:别想|跑不了)|活不下来|只会剩)", "threat", 0.75, "威胁"),
]


def _load_speech_act_rules(filepath: str | None = None) -> list[tuple]:
    """加载话语行为规则。优先从 JSON 文件加载，失败则使用内建默认值。

    JSON 格式: [{"pattern": "...", "type": "...", "confidence": 0.85, "label": "..."}, ...]

    Args:
        filepath: 自定义规则文件路径。None 时使用资产目录下的 speech_act_rules.json

    Returns:
        [(pattern_str, act_type, confidence, label), ...] 列表
    """
    json_path = Path(filepath) if filepath else assets.data_file("speech_act_rules.json")

    # 读 + 解析（失败回退内建规则）统一走 assets.load_json_or
    raw = assets.load_json_or(json_path, _SPEECH_ACT_RULES_BUILTIN, kind="话语行为规则")
    if raw is _SPEECH_ACT_RULES_BUILTIN:
        # 文件不存在（无告警）或解析失败（已告警）：直接使用内建规则
        builtin_rules: list[tuple] = _SPEECH_ACT_RULES_BUILTIN
        return builtin_rules

    if not isinstance(raw, list):
        logger.warning("话语行为规则文件应为 JSON 数组 %s，使用内建规则", json_path)
        return _SPEECH_ACT_RULES_BUILTIN

    result = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pattern = item.get("pattern")
        act_type = item.get("type")
        confidence = item.get("confidence", 0.8)
        label = item.get("label", "")
        if pattern and act_type:
            result.append((pattern, act_type, float(confidence), label))

    return result if result else _SPEECH_ACT_RULES_BUILTIN


# 模块级初始化：从 JSON 文件加载（如存在），否则用内建值
SPEECH_ACT_RULES = _load_speech_act_rules()

# 编译正则
COMPILED_RULES = [(re.compile(p, re.UNICODE), act_type, conf, label) for p, act_type, conf, label in SPEECH_ACT_RULES]


# ──────────────────────────────────────────────
# 语义兜底：原型句库 + TF-IDF
# ──────────────────────────────────────────────

try:  # 可选依赖：semantic_matcher 与其上级模块一起缺失时静默降级为「只用规则」
    from semantic_matcher import SemanticMatcher, TfidfBackend

    HAS_SEMANTIC = True
except ImportError:  # pragma: no cover - 仅异常环境
    SemanticMatcher = None  # type: ignore[assignment,misc]
    TfidfBackend = None  # type: ignore[assignment,misc]
    HAS_SEMANTIC = False

_SEMANTIC_THRESHOLD = 0.34
_PROTOTYPE_META: dict[str, dict] = {}
_PROTOTYPE_MATCHER: "SemanticMatcher | None" = None


def _load_prototype_matcher() -> "SemanticMatcher | None":
    """加载原型句库并构建 TF-IDF 匹配器（进程内只构建一次）

    文件缺失/格式错误时返回 None —— 语义兜底是可选增强，不能因此让分类崩掉。
    """
    global _PROTOTYPE_MATCHER, _SEMANTIC_THRESHOLD
    if _PROTOTYPE_MATCHER is not None:
        return _PROTOTYPE_MATCHER
    if not HAS_SEMANTIC:
        return None

    payload = assets.load_json_or(assets.data_file("speech_act_prototypes.json"), {}, kind="话语行为原型句库")
    prototypes = payload.get("prototypes") if isinstance(payload, dict) else None
    if not isinstance(prototypes, list):
        return None

    texts: list[str] = []
    for item in prototypes:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text or not item.get("type"):
            continue
        texts.append(text)
        _PROTOTYPE_META[text] = {"type": item["type"], "label": item.get("label", item["type"])}

    if not texts:
        return None
    threshold = payload.get("threshold") if isinstance(payload, dict) else None
    if isinstance(threshold, (int, float)) and 0 < float(threshold) < 1:
        _SEMANTIC_THRESHOLD = float(threshold)

    matcher = SemanticMatcher(backend=TfidfBackend())
    matcher.fit(texts)
    _PROTOTYPE_MATCHER = matcher
    return matcher


def build_semantic_matcher() -> "SemanticMatcher | None":
    """对外暴露的匹配器构建入口（懒加载、进程内复用）

    主管线在 ``main()`` 里调用一次，把返回值传给 :func:`classify_with_context`；
    测试可直接用 ``build_semantic_matcher() is not None`` 判断兜底是否就绪。
    """
    return _load_prototype_matcher()


# ──────────────────────────────────────────────
# 分类
# ──────────────────────────────────────────────


def classify_speech_acts(text: str, matcher: "SemanticMatcher | None" = None) -> list[dict]:
    """对单条台词分类话语行为

    同一行为类型只保留置信度最高的一次匹配，避免多条规则命中同一类型时产生重复。
    使用 dict 存储最优结果，避免每次匹配都重建列表，时间复杂度从 O(n²) 降至 O(n)。

    规则全部不命中时（含蓄表达、反讽、只有语气词），若传入 ``matcher``，
    用 TF-IDF 余弦相似度在原型句库里找最近的句式，给一个**低置信度**标签
    （上限 0.5），并标 ``source="semantic"`` 以便下游区分规则命中与语义近似。

    Args:
        text: 台词文本
        matcher: 可选的语义匹配器（由 :func:`build_semantic_matcher` 构建）
    """
    if not isinstance(text, str) or not text:
        return []
    best: dict[str, tuple[float, str]] = {}  # type → (confidence, label)
    for pattern, act_type, confidence, label in COMPILED_RULES:
        if pattern.search(text):
            # 同类型只保留置信度最高的匹配
            if act_type in best and best[act_type][0] >= confidence:
                continue
            best[act_type] = (confidence, label)

    acts = [{"type": act_type, "label": label, "confidence": conf} for act_type, (conf, label) in best.items()]
    if acts or matcher is None:
        return acts

    semantic = _semantic_fallback(text, matcher)
    return [semantic] if semantic else []


def _semantic_fallback(text: str, matcher: "SemanticMatcher") -> dict | None:
    """用原型句相似度为无规则命中的台词补一个低置信度行为标签"""
    if not text.strip():
        return None
    try:
        results = matcher.search(text, top_k=1)
    except (ValueError, ZeroDivisionError):  # 空语料/全 OOV：静默降级
        return None
    if not results:
        return None
    proto_text, score = results[0]
    if score < _SEMANTIC_THRESHOLD:
        return None
    meta = _PROTOTYPE_META.get(proto_text)
    if not meta:
        return None
    return {
        "type": meta["type"],
        "label": meta["label"],
        # 语义近似最高只给 0.5：它说明「像这类行为」，不是规则级证据
        "confidence": round(min(score * 0.6, 0.5), 2),
        "source": "semantic",
    }


# ──────────────────────────────────────────────
# 上下文感知分类（升级新增）
# ──────────────────────────────────────────────


def classify_with_context(
    lines: list[dict],
    window: int = 2,
    matcher: "SemanticMatcher | None" = None,
) -> list[list[dict]]:
    """上下文感知的话语行为分类

    考虑前 window 条台词的场景和对象，调整分类置信度。
    例如：前一条是质问时，当前条的省略号更可能是回避而非克制。

    Args:
        lines: annotated_lines 列表（每条含 text 和 context）
        window: 上下文窗口大小
        matcher: 可选语义匹配器（规则未命中时兜底）

    Returns:
        每条台词的话语行为分类结果列表
    """
    results: list[list[dict]] = []
    if not isinstance(lines, list):
        return results
    try:
        window = max(0, int(window))
    except (TypeError, ValueError):
        window = 2

    for i, line in enumerate(lines):
        if not isinstance(line, dict):
            results.append([])
            continue
        text = line.get("text", "")
        if not isinstance(text, str) or not text or line.get("source") == "archive":
            results.append([])
            continue

        acts = classify_speech_acts(text, matcher)

        # 收集上下文中的行为类型
        prev_act_types: set[str] = set()
        for j in range(max(0, i - window), i):
            if j < len(results):
                for act in results[j]:
                    prev_act_types.add(act["type"])

        # 上下文调整规则
        for act in acts:
            # 规则1：前一条是质问 → 当前省略号更可能是回避
            if "question" in prev_act_types and act["type"] == "evade":
                act["confidence"] = min(act["confidence"] + 0.15, 1.0)
                act["context_boost"] = "preceded_by_question"

            # 规则2：前一条是宽慰 → 当前承诺更可能是回应性承诺
            if "comfort" in prev_act_types and act["type"] == "commit":
                act["confidence"] = min(act["confidence"] + 0.10, 1.0)
                act["context_boost"] = "response_to_comfort"

            # 规则3：前一条是回避 → 当前质问更可能是追问
            if "evade" in prev_act_types and act["type"] == "question":
                act["confidence"] = min(act["confidence"] + 0.12, 1.0)
                act["context_boost"] = "follow_up_question"

            # 规则4：前一条是存在表达 → 当前宽慰更可能是告别前的安慰
            if "presence" in prev_act_types and act["type"] == "comfort":
                act["confidence"] = min(act["confidence"] + 0.08, 1.0)
                act["context_boost"] = "farewell_comfort"

        results.append(acts)

    return results


# ──────────────────────────────────────────────
# 行为链检测（升级新增）
# ──────────────────────────────────────────────


def detect_behavior_chains(
    lines: list[dict],
    min_chain_length: int = 3,
    min_occurrences: int = 2,
) -> list[dict]:
    """检测重复出现的行为链模式

    行为链是连续多条台词的话语行为序列，如：
    质问 → 回避 → 宽慰 → 承诺（"接纳仪式"）
    质问 → 质问 → 回避（"追问模式"）

    Args:
        lines: annotated_lines 列表
        min_chain_length: 最小链长度
        min_occurrences: 最小出现次数

    Returns:
        检测到的行为链模式列表
    """
    from collections import Counter

    # 提取行为序列
    if not isinstance(lines, list):
        return []
    try:
        min_chain_length = max(1, int(min_chain_length))
    except (TypeError, ValueError):
        min_chain_length = 3
    try:
        min_occurrences = max(1, int(min_occurrences))
    except (TypeError, ValueError):
        min_occurrences = 2
    act_sequence: list[str] = []
    for line in lines:
        if not isinstance(line, dict) or line.get("source") == "archive":
            continue
        acts = line.get("speech_acts", [])
        if isinstance(acts, list) and acts:
            valid_acts = [a for a in acts if isinstance(a, dict) and isinstance(a.get("type"), str) and a["type"]]
            if not valid_acts:
                continue
            # 取置信度最高的行为（过滤 None/字符串/NaN 等非有限数值，防比较 TypeError）
            best_act = max(
                valid_acts,
                key=lambda a: (
                    float(a["confidence"])
                    if isinstance(a.get("confidence"), (int, float)) and a.get("confidence") == a.get("confidence")
                    else 0.0
                ),
            )
            act_sequence.append(best_act["type"])

    if len(act_sequence) < min_chain_length:
        return []

    # 提取所有 n-gram（n = min_chain_length 到 min_chain_length + 2）
    chain_counter: Counter = Counter()
    for n in range(min_chain_length, min(min_chain_length + 3, len(act_sequence) + 1)):
        for i in range(len(act_sequence) - n + 1):
            chain = tuple(act_sequence[i : i + n])
            chain_counter[chain] += 1

    # 筛选高频链
    chains: list[dict] = []
    for chain, count in chain_counter.most_common(20):
        if count < min_occurrences:
            break

        # 生成自然语言描述
        labels = [ACT_TYPE_LABELS.get(t, t) for t in chain]
        chain_desc = " → ".join(labels)

        # 解读行为链的含义
        interpretation = _interpret_chain(chain)

        chains.append(
            {
                "chain": list(chain),
                "labels": labels,
                "description": chain_desc,
                "count": count,
                "interpretation": interpretation,
                "rule": f"存在重复行为链「{chain_desc}」（出现{count}次）——{interpretation}",
            }
        )

    return chains


def _interpret_chain(chain: tuple[str, ...]) -> str:
    """解读行为链的含义"""
    chain_str = "→".join(chain)

    # 预定义的链解读
    interpretations = {
        "question→evade→comfort": "先追问立场，再回避自己的感受，最后宽慰对方——典型的'先确认再安抚'模式",
        "question→evade→commit": "追问后回避，最终做出承诺——'被逼表态'模式",
        "comfort→commit→presence": "宽慰后承诺，最后确认存在——'告别仪式'模式",
        "evade→restrain→comfort": "先回避，再克制，最后宽慰——'自我压抑后转向关怀'模式",
        "question→question→evade": "连续追问后回避——'追问到沉默'模式",
        "invite→commit": "邀请后承诺——'共同行动'模式",
        "comfort→comfort": "连续宽慰——'深度安抚'模式",
    }

    if chain_str in interpretations:
        return interpretations[chain_str]

    # 通用解读
    if "question" in chain and "evade" in chain:
        return "包含追问与回避的交互，体现角色在信息交换中的保留态度"
    if "comfort" in chain and "commit" in chain:
        return "包含宽慰与承诺，体现角色在情感支持中的坚定姿态"
    if chain.count(chain[0]) == len(chain):
        return f"连续重复{ACT_TYPE_LABELS.get(chain[0], chain[0])}行为，体现角色在此类场景中的持续性"

    return "体现角色在特定场景中的固定行为序列"


def detect_emotion_asymmetry(
    profile: dict,
) -> list[dict]:
    """检测角色对不同对象的情感不对称

    例如：对 A 宽慰但对 B 回避 → 角色对两人的信任度不同
    """
    if not isinstance(profile, dict):
        return []
    by_interlocutor = profile.get("by_interlocutor", {})
    if not isinstance(by_interlocutor, dict):
        return []
    asymmetries: list[dict] = []

    persons = [k for k in by_interlocutor if isinstance(k, str)]
    for i in range(len(persons)):
        for j in range(i + 1, len(persons)):
            p1, p2 = persons[i], persons[j]
            if p1 == "unknown" or p2 == "unknown":
                continue

            raw1 = by_interlocutor[p1]
            raw2 = by_interlocutor[p2]
            if not isinstance(raw1, dict) or not isinstance(raw2, dict):
                continue
            acts1 = {k: v for k, v in raw1.items() if isinstance(v, (int, float)) and v == v}
            acts2 = {k: v for k, v in raw2.items() if isinstance(v, (int, float)) and v == v}
            total1 = sum(acts1.values()) or 1
            total2 = sum(acts2.values()) or 1

            # 找出差异最大的行为类型
            all_types = set(acts1.keys()) | set(acts2.keys())
            max_delta: float = 0.0
            max_type = ""
            for t in all_types:
                pct1 = acts1.get(t, 0) / total1
                pct2 = acts2.get(t, 0) / total2
                delta = abs(pct1 - pct2)
                if delta > max_delta:
                    max_delta = delta
                    max_type = t

            if max_delta > 0.2 and max_type:
                label = ACT_TYPE_LABELS.get(max_type, max_type)
                pct1 = acts1.get(max_type, 0) / total1
                pct2 = acts2.get(max_type, 0) / total2
                more_to = p1 if pct1 > pct2 else p2
                less_to = p2 if pct1 > pct2 else p1

                asymmetries.append(
                    {
                        "persons": [p1, p2],
                        "act_type": max_type,
                        "delta": round(max_delta, 3),
                        "rule": (
                            f"对{more_to}的{label}行为显著多于对{less_to}"
                            f"（差异{max_delta:.0%}）——角色对两人的态度存在明显不对称"
                        ),
                    }
                )

    return asymmetries


# ──────────────────────────────────────────────
# 画像构建
# ──────────────────────────────────────────────


def build_speech_act_profile(annotated_lines: list[dict]) -> dict:
    """构建话语行为分布画像"""
    from collections import defaultdict

    global_dist: dict[str, int] = defaultdict(int)
    by_situation: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_interlocutor: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_phase: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    lines_with_acts = 0
    semantic_lines = 0

    if not isinstance(annotated_lines, list):
        annotated_lines = []
    for line in annotated_lines:
        # 先判类型再取字段（原顺序颠倒导致非 dict 行在 isinstance 检查前就 AttributeError）
        if not isinstance(line, dict):
            continue
        # 只分析语音和剧情行
        if line.get("source") == "archive":
            continue
        acts = line.get("speech_acts", [])
        if not acts or not isinstance(acts, list):
            continue
        lines_with_acts += 1
        if any(isinstance(act, dict) and act.get("source") == "semantic" for act in acts):
            semantic_lines += 1

        ctx = line.get("context")
        if not isinstance(ctx, dict):
            ctx = {}
        sit_raw = ctx.get("situation_type")
        situation: str = sit_raw if isinstance(sit_raw, str) and sit_raw else "unknown"
        int_raw = ctx.get("interlocutor")
        interlocutor: str = int_raw if isinstance(int_raw, str) and int_raw else "unknown"
        ph_raw = ctx.get("phase")
        phase: str = ph_raw if isinstance(ph_raw, str) and ph_raw else "unknown"

        for act in acts:
            if not isinstance(act, dict) or not isinstance(act.get("type"), str):
                continue
            # 语义兜底标签（source=semantic）只保留在行级，不进入画像：
            # 它靠 TF-IDF 原型相似度得出，实测在中文短句上精度有限，
            # 混进 global/by_* 的分布会让 detect_behavioral_patterns 生成假规则。
            if act.get("source") == "semantic":
                continue
            act_type = str(ACT_TYPE_ALIASES.get(act["type"], act["type"]))
            global_dist[act_type] += 1
            by_situation[situation][act_type] += 1
            by_interlocutor[interlocutor][act_type] += 1
            by_phase[phase][act_type] += 1

    # 归一化全局分布
    total = sum(global_dist.values()) or 1
    global_pct = {k: round(v / total, 3) for k, v in global_dist.items()}

    return {
        "global": global_pct,
        "global_raw": dict(global_dist),
        "by_situation": {k: dict(v) for k, v in by_situation.items()},
        "by_interlocutor": {k: dict(v) for k, v in by_interlocutor.items()},
        "by_phase": {k: dict(v) for k, v in by_phase.items()},
        "total_acts": sum(global_dist.values()),
        "lines_with_acts": lines_with_acts,
        "semantic_labeled_lines": semantic_lines,
    }


# ──────────────────────────────────────────────
# 行为模式检测
# ──────────────────────────────────────────────


def detect_behavioral_patterns(profile: dict) -> list[dict]:
    """检测行为模式，生成可直接写入 Persona 的规则"""
    patterns: list[dict[str, Any]] = []
    if not isinstance(profile, dict):
        return patterns

    def _as_num(val: Any) -> float:
        if isinstance(val, (int, float)) and val == val:
            return float(val)
        return 0.0

    raw_g = profile.get("global")
    global_dist: dict = raw_g if isinstance(raw_g, dict) else {}
    raw_s = profile.get("by_situation")
    by_situation: dict = raw_s if isinstance(raw_s, dict) else {}
    raw_i = profile.get("by_interlocutor")
    by_interlocutor: dict = raw_i if isinstance(raw_i, dict) else {}
    raw_p = profile.get("by_phase")
    by_phase: dict = raw_p if isinstance(raw_p, dict) else {}
    raw_cs = by_situation.get("comfort")
    comfort_sit: dict = raw_cs if isinstance(raw_cs, dict) else {}
    raw_cts = by_situation.get("confront")
    confront_sit: dict = raw_cts if isinstance(raw_cts, dict) else {}

    # 模式1：高回避倾向
    evade_ratio = _as_num(global_dist.get("evade", 0))
    if evade_ratio > 0.12:
        patterns.append(
            {
                "pattern": "high_evade",
                "rule": f"在被追问时倾向回避直接回答（回避行为占比{evade_ratio:.0%}），常用省略号结尾或反问代替回答",
                "layer": 0,
                "confidence": min(evade_ratio * 3, 1.0),
            }
        )

    # 模式2：选择性邀请
    # by_situation 使用原始计数，需要归一化后比较
    comfort_total = sum(_as_num(v) for v in comfort_sit.values()) or 1
    confront_total = sum(_as_num(v) for v in confront_sit.values()) or 1
    comfort_invite_ratio = _as_num(comfort_sit.get("invite", 0)) / comfort_total
    confront_invite_ratio = _as_num(confront_sit.get("invite", 0)) / confront_total
    if comfort_invite_ratio > 0 and confront_invite_ratio == 0:
        patterns.append(
            {
                "pattern": "selective_invite",
                "rule": "只在安慰他人时发出邀请，在面对对抗时从不邀请——即使在冲突中也保持邀请姿态是罕见的",
                "layer": 0,
                "confidence": 0.7,
            }
        )

    # 模式3：克制型情感表达
    restrain_ratio = _as_num(global_dist.get("restrain", 0))
    comfort_ratio = _as_num(global_dist.get("comfort", 0))
    if restrain_ratio > 0.08 and comfort_ratio > 0.08:
        patterns.append(
            {
                "pattern": "restrained_consolation",
                "rule": "安慰他人时倾向用克制的表达（先说'我明白'，再轻描淡写地宽慰），而不是热情的鼓励",
                "layer": 2,
                "confidence": min((restrain_ratio + comfort_ratio) * 2, 1.0),
            }
        )

    # 模式4：对象差异化
    for person, raw_p_acts in by_interlocutor.items():
        if person == "unknown" or not isinstance(raw_p_acts, dict) or not raw_p_acts:
            continue
        p_counts: dict = {k: _as_num(v) for k, v in raw_p_acts.items() if _as_num(v) > 0}
        if not p_counts:
            continue
        total_person = sum(p_counts.values()) or 1
        dominant_act = max(p_counts, key=lambda k: p_counts[k])
        dominant_pct = p_counts[dominant_act] / total_person
        if dominant_pct > 0.3 and p_counts[dominant_act] >= 2:
            act_label = ACT_TYPE_LABELS.get(dominant_act, dominant_act)
            patterns.append(
                {
                    "pattern": f"interlocutor_{dominant_act}",
                    "rule": f"对{person}的对话中，{act_label}行为占比最高（{dominant_pct:.0%}）——用{act_label}的方式回应{person}",  # noqa: E501  (中文消息折行破坏可读性)
                    "layer": 4,
                    "confidence": min(dominant_pct, 0.9),
                }
            )

    # 模式5：时期偏移
    if len(by_phase) >= 2:
        for phase_id, phase_acts in by_phase.items():
            if phase_id == "unknown" or not isinstance(phase_acts, dict) or not phase_acts:
                continue
            phase_total = sum(_as_num(v) for v in phase_acts.values()) or 1
            for act_type, raw_count in phase_acts.items():
                count = _as_num(raw_count)
                phase_pct = count / phase_total
                global_pct = _as_num(global_dist.get(act_type, 0))
                delta = phase_pct - global_pct
                if abs(delta) > 0.15 and count >= 2:
                    act_label = ACT_TYPE_LABELS.get(act_type, act_type)
                    direction = "显著增多" if delta > 0 else "显著减少"
                    patterns.append(
                        {
                            "pattern": f"phase_shift_{phase_id}_{act_type}",
                            "rule": f"{phase_id}时期，{act_label}行为{direction}（偏移{abs(delta):.0%}）",
                            "layer": 2,
                            "confidence": min(abs(delta) * 2, 0.9),
                        }
                    )

    # 按置信度排序
    patterns.sort(key=lambda p: p.get("confidence", 0), reverse=True)

    return patterns


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def main():
    cli.require_assets()

    parser = argparse.ArgumentParser(description="话语行为分析器")
    parser.add_argument("--context-json", required=True, help="context.json 路径")
    parser.add_argument("--output-profile", help="话语行为画像输出路径（默认不输出独立文件）")
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="启用语义兜底（原型句相似度补标签）。默认关闭：TF-IDF 对中文短句的"
        "区分力有限，实测会把「你会感染的」判成宽慰，混进生产数据反而降低可信度。"
        "开启后语义标签只写进行级 speech_acts、置信度上限 0.5，且不进画像统计。",
    )
    args = parser.parse_args()

    context = cli.load_input_json(args.context_json)

    # 语义兜底（默认关闭，--semantic 显式开启）
    matcher = build_semantic_matcher() if args.semantic else None

    # 分类话语行为（使用上下文感知分类）
    raw_lines = context.get("annotated_lines")
    if not isinstance(raw_lines, list):
        cli.fail_usage("context.json 的 annotated_lines 字段缺失或不是数组")
    # 归一化非 dict 行与缺失/非 str 的 text（保持索引对齐），并确保 context 字段为 dict 或缺省
    annotated_lines: list[dict] = []
    for ln in raw_lines:
        row = dict(ln) if isinstance(ln, dict) else {}
        if not isinstance(row.get("text"), str):
            row["text"] = str(row.get("text") or "")
        # 注意 context 为 JSON null（None）时也必须规整为 {}：
        # 否则写回 context.json 后 relationship_graph 等下游的 line.get("context", {}).get() 会连环崩溃
        if not isinstance(row.get("context"), dict):
            row["context"] = {}
        annotated_lines.append(row)
    context["annotated_lines"] = annotated_lines

    has_non_archive_text = any(ln.get("source") != "archive" and ln.get("text", "").strip() for ln in annotated_lines)
    if not has_non_archive_text:
        cli.safe_print("错误：context.json 中没有非档案对话文本，拒绝覆盖上下文或产出空画像", file=sys.stderr)
        sys.exit(cli.EXIT_FAILURE)

    context_results = classify_with_context(annotated_lines, matcher=matcher)

    semantic_count = 0
    for idx, line in enumerate(annotated_lines):
        if line.get("source") == "archive":
            continue
        if idx < len(context_results):
            line["speech_acts"] = context_results[idx]
        else:
            line["speech_acts"] = classify_speech_acts(line["text"], matcher)
        if any(isinstance(act, dict) and act.get("source") == "semantic" for act in line["speech_acts"]):
            semantic_count += 1

    # 构建画像
    profile = build_speech_act_profile(context["annotated_lines"])

    # 检测行为模式
    patterns = detect_behavioral_patterns(profile)

    # 检测行为链（升级新增）
    chains = detect_behavior_chains(context["annotated_lines"])
    if chains:
        for chain in chains:
            patterns.append(
                {
                    "pattern": f"chain_{'_'.join(chain['chain'])}",
                    "rule": chain["rule"],
                    "layer": 2,
                    "confidence": min(chain["count"] / 5, 0.9),
                }
            )

    # 检测情感不对称（升级新增）
    asymmetries = detect_emotion_asymmetry(profile)
    if asymmetries:
        for asym in asymmetries:
            patterns.append(
                {
                    "pattern": f"asymmetry_{asym['act_type']}",
                    "rule": asym["rule"],
                    "layer": 4,
                    "confidence": min(asym["delta"] * 2, 0.9),
                }
            )

    # 回写 context.json
    atomic_write_json(args.context_json, context)

    # 输出画像
    profile["behavioral_patterns"] = patterns
    if args.output_profile:
        atomic_write_json(args.output_profile, profile)

    cli.safe_print(
        json.dumps(
            {
                "success": True,
                "total_acts": profile["total_acts"],
                "lines_with_acts": profile["lines_with_acts"],
                "semantic_fallback_lines": semantic_count,
                "patterns_detected": len(patterns),
                "top_acts": list(sorted(profile["global"].items(), key=lambda x: -x[1]))[:5],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
