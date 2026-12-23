#!/usr/bin/env python3
"""
phase_inferrer.py — 多层级时期自动推断引擎

消除手动映射依赖，从 PRTS 元数据自动推断角色/章节时期。

推断优先级（从高到低）：
1. 内容精确匹配 (PHASE_PATTERNS)  — 正则，最高优先
2. 内容关键词匹配 (PHASE_KEYWORDS)  — 包含匹配，次优先
3. PRTS 活动元数据  — 从活动页面的 {{活动信息}} 模板提取
4. PRTS 分类标签  — 干员页面的"属于XX的干员"分类
5. 章节代码映射  — CHAPTER_PHASE_MAP（保留作为快速路径）
6. 内容聚类 fallback  — 对话内容关键词聚合推断
7. 交互式 CLI  — 置信度不足时提示用户

每条推断结果附带 source 字段，说明推断依据，便于审查。
"""

import json
import re
import sys
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from constants import (
    ACTIVITY_PHASE_MAP,
    CHAPTER_PHASE_MAP,  # noqa: F401  (保留兼容导入)
    CLUSTER_KEYWORDS,
    CURRENT_PHASE_CUES,
    FACTION_CATEGORY_PHASE,
    PHASE_KEYWORDS,
    PHASE_ORDER,
    PHASE_PATTERNS,
    PHASE_SORT_INDEX,
    PHASE_STRONG_MARKERS,
    PHASE_TIMELINE_CUES,
    PHASE_WEAK_MARKERS,
    chapter_code_to_phase,
    chapter_number_to_phase,
)
from prts_client import fetch_page_categories as _fetch_page_categories
from prts_client import is_offline as _prts_is_offline
from shared_utils import setup_logging

logger = setup_logging("phase_inferrer")


def fetch_page_categories(page_title: str) -> list[str]:
    """获取 PRTS 页面的分类标签（委托给 prts_client）"""
    categories: list[str] = _fetch_page_categories(page_title)
    return categories


def fetch_activity_info(page_title: str) -> dict:
    """从 PRTS 活动页面提取 {{活动信息}} 模板数据（委托给 prts_client）"""
    from prts_client import fetch_activity_info as _prts_fetch_activity_info

    info: dict[str, Any] = _prts_fetch_activity_info(page_title)
    return info


# ──────────────────────────────────────────────
# 推断引擎
# ──────────────────────────────────────────────


class PhaseInferenceResult:
    """时期推断结果，附带推断来源和置信度"""

    def __init__(self, phase: str, source: str, confidence: str = "low"):
        """
        Args:
            phase: 推断的时期 (early/integration/chernobog/babel/resurrected/rhodes/unknown)
            source: 推断来源描述
            confidence: 置信度 (high/medium/low)
        """
        self.phase = phase
        self.source = source
        self.confidence = confidence
        # 证据链与投票分布：在 __init__ 中显式声明，
        # 避免调用方 hasattr/getattr 探测时行为不一致（此前仅部分构造路径会设置）。
        self.evidence: list[dict] = []
        self.votes: dict[str, float] = {}
        # v3.8.0：结论粒度。line = 这条台词自身有证据；corpus = 角色级语料归属；
        # prior = 仅由默认值/常量表分配。下游（temporal_slicer）只把 line 当时间线切片。
        self.phase_scope: str = "line"
        self.candidates: list[str] = []

    def to_dict(self) -> dict:
        return {
            "phase": self.phase,
            "source": self.source,
            "confidence": self.confidence,
            "phase_scope": self.phase_scope,
            "evidence": list(self.evidence),
            "votes": dict(self.votes),
            "candidates": list(self.candidates),
        }


def infer_phase_from_content(text: str) -> PhaseInferenceResult | None:
    """从文本内容推断时期（优先级 1-2）

    Returns:
        PhaseInferenceResult 或 None（无法从内容推断）
    """
    if not isinstance(text, str) or not text:
        return None
    # 优先级 1：精确模式匹配
    for pattern, phase in PHASE_PATTERNS:
        if pattern.search(text):
            return PhaseInferenceResult(phase, f"内容正则匹配: {pattern.pattern}", "high")

    # 优先级 2：关键词匹配
    for phase, keywords in PHASE_KEYWORDS.items():
        matched = [kw for kw in keywords if kw in text]
        if matched:
            return PhaseInferenceResult(phase, f"内容关键词匹配: {', '.join(matched)}", "medium")

    return None


def infer_phase_from_chapter_code(chapter: str) -> PhaseInferenceResult | None:
    """从章节代码推断时期（优先级 5）

    统一委托给 :func:`constants.chapter_code_to_phase`，支持 ``第N章``、
    ``7-10`` 主线数字代码、``H13-1`` 高难代码、``BB-``/``DM-`` 活动代码，
    不再因为活动前缀多义（如 LT-）或主线代码格式遗漏而误判。
    """
    if not chapter:
        return None
    phase = chapter_code_to_phase(chapter)
    if phase:
        return PhaseInferenceResult(phase, f"章节代码映射: {chapter.strip()} → {phase}", "medium")
    return None


# 活动元数据查询结果缓存（不写回全局常量 ACTIVITY_PHASE_MAP）
_ACTIVITY_INFO_CACHE: dict[str, PhaseInferenceResult] = {}


def infer_phase_from_activity_meta(chapter: str) -> PhaseInferenceResult | None:
    """从 PRTS 活动元数据推断时期（优先级 3）

    自动从活动页面提取 {{活动信息}} 模板，匹配活动名称。
    离线模式（``ARKNIGHTS_OFFLINE=1``）下只查本地已知映射，不发起网络请求。
    """
    if not chapter:
        return None
    # 先检查已知活动名映射（缓存）
    for activity, phase in ACTIVITY_PHASE_MAP.items():
        if activity in chapter:
            return PhaseInferenceResult(phase, f"活动名称映射: {activity} → {phase}", "medium")

    if _prts_is_offline():
        return None

    # 尝试从 PRTS 获取活动信息
    code_match = re.match(r"^([A-Z]+)-", chapter)
    if code_match:
        code_prefix = code_match.group(1)
        activity_page = _find_activity_page(code_prefix, chapter)
        if activity_page:
            if activity_page in _ACTIVITY_INFO_CACHE:
                return _ACTIVITY_INFO_CACHE[activity_page]
            info = fetch_activity_info(activity_page)
            if info:
                name = str(info.get("名称缩短") or info.get("名称") or "").strip()
                act_type = str(info.get("类型", "") or "")
                if name:
                    inferred = _infer_phase_from_activity_type(name, act_type, info)
                    if inferred:
                        _ACTIVITY_INFO_CACHE[activity_page] = inferred
                        return inferred

    return None


def _strong_marker_hits(text: str) -> dict[str, list[str]]:
    """单条台词命中的强时期标记（时期 → 命中词列表）

    强标记是只在特定时期成立的专有名词（特蕾西娅、伦蒂尼姆、塔露拉…），
    命中即可作为**行级**证据；通用词（佣兵、战场、感染者）不在此列。
    """
    hits: dict[str, list[str]] = {}
    for phase, keywords in PHASE_STRONG_MARKERS.items():
        matched = [kw for kw in keywords if kw in text]
        if matched:
            hits[phase] = matched
    return hits


def infer_phase_from_strong_marker(text: str) -> PhaseInferenceResult | None:
    """从单条台词中的强时期标记推断时期（行级证据）

    多个时期同时命中时按 PHASE_ORDER 取靠前者，并降为 low 置信度
    （一句台词里出现两个时期的名字，本身说明它跨越了时期）。
    """
    hits = _strong_marker_hits(text)
    if not hits:
        return None
    best_phase = min(hits, key=lambda p: PHASE_SORT_INDEX.get(p, len(PHASE_SORT_INDEX)))
    confidence = "low" if len(hits) > 1 else "medium"
    return PhaseInferenceResult(
        best_phase,
        f"强标记: {', '.join(hits[best_phase][:5])}",
        confidence,
    )


def infer_phase_from_operator_categories(operator_name: str) -> PhaseInferenceResult | None:
    """从干员 PRTS 分类标签推断默认时期（优先级 4）

    干员页面的"分类:属于XX的干员"标签可以推断角色的主要时期。
    """
    categories = fetch_page_categories(operator_name)
    for cat in categories:
        if cat in FACTION_CATEGORY_PHASE:
            phase = FACTION_CATEGORY_PHASE[cat]
            return PhaseInferenceResult(
                phase,
                f"PRTS分类标签: '{cat}' → {phase}",
                "medium",
            )

    # 是干员但没有阵营分类 —— 不再硬编码 early。
    # 旧实现返回 (early, low)，被 infer_default_phase_for_operator 当作兜底采纳，
    # 等于把所有无分类干员都当成早期角色。
    is_operator = any("干员" in c for c in categories)
    if is_operator:
        return PhaseInferenceResult(
            "unknown",
            "干员页面无阵营分类，无法推断默认时期",
            "low",
        )

    return None


def infer_phase_from_content_cluster(texts: list[str]) -> PhaseInferenceResult | None:
    """从多条对话内容聚类推断时期（**语料级倾向**，不能给单条台词定性）

    强标记权重 2、弱标记权重 1；至少命中 1 个强标记才给结论。
    旧实现等权计票，导致「佣兵」「战场」「行动」这类全时期通用词
    把任何角色的整份语料都压到 early（W 的 38 条语音即如此）。
    """
    scores: dict[str, float] = {phase: 0.0 for phase in PHASE_ORDER}
    strong_hits: dict[str, int] = {phase: 0 for phase in PHASE_ORDER}
    matched_keywords: dict[str, list[str]] = {phase: [] for phase in PHASE_ORDER}

    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        for phase, keywords in PHASE_STRONG_MARKERS.items():
            for kw in keywords:
                if kw in text:
                    scores[phase] += 2
                    strong_hits[phase] += 1
                    if kw not in matched_keywords[phase]:
                        matched_keywords[phase].append(kw)
        for phase, keywords in PHASE_WEAK_MARKERS.items():
            for kw in keywords:
                if kw in text:
                    scores[phase] += 1
                    if kw not in matched_keywords[phase]:
                        matched_keywords[phase].append(kw)

    if not any(strong_hits.values()):
        # 只有弱标记：说明这份语料没有任何时期专有名词，宁可不判
        return None

    best_phase = max(scores, key=lambda p: (scores[p], strong_hits[p], -PHASE_SORT_INDEX.get(p, 99)))
    total = sum(scores.values())
    ratio = scores[best_phase] / total if total > 0 else 0

    confidence = "low"
    if ratio >= 0.6 and strong_hits[best_phase] >= 2 and scores[best_phase] >= 8:
        confidence = "medium"

    return PhaseInferenceResult(
        best_phase,
        f"内容聚类: {best_phase} ({scores[best_phase]:.0f}/{total:.0f} 分, "
        f"强标记 {strong_hits[best_phase]} 次, "
        f"关键词: {', '.join(matched_keywords[best_phase][:5])})",
        confidence,
    )


# ──────────────────────────────────────────────
# 辅助函数
# ──────────────────────────────────────────────


def _find_activity_page(code_prefix: str, chapter: str) -> str | None:
    """从章节代码和名称推测活动页面名

    策略：
    1. 从章节名中提取中文活动名（如 "DM-ST-1 求生/NBT" → 无直接活动名）
    2. 用代码前缀查 PRTS（如 "DM" → 查询 DM 系列活动）
    """
    # 代码前缀 → 已知活动页面名映射
    # 注意：WD- 前缀横跨遗尘漫步、赤角小镇之围、绿洲惊雷等多个无关活动/故事，
    # LT- 更是消歧义页（LT-1 等），不能把 LT/WD 硬映射到单一活动。
    CODE_TO_ACTIVITY = {  # noqa: N806  (模块常量风格)
        "DM": "生于黑夜",
        "BB": "巴别塔",
    }

    if code_prefix in CODE_TO_ACTIVITY:
        return CODE_TO_ACTIVITY[code_prefix]

    # 尝试直接用章节名中的中文部分
    cn_match = re.search(r"[A-Z]+-ST-\d+\s+(.+?)(?:/NBT)?$", chapter)
    if cn_match:
        potential_name = cn_match.group(1).strip()
        # 验证是否是有效的 PRTS 页面
        cats = fetch_page_categories(potential_name)
        if any("支线故事" in c or "主线" in c for c in cats):
            return potential_name

    return None


def _infer_phase_from_activity_type(name: str, act_type: str, info: dict) -> PhaseInferenceResult | None:
    """从活动类型和名称推断时期

    规则：
    - 主线第N章 → chapter_number_to_phase（0-3切城、4-6整合、7-8切城、9+维多利亚/新主线）
    - 支线故事 → 需要根据名称关键词判断
    """
    name = str(name or "")
    act_type = str(act_type or info.get("类型", "") or "")
    # 检查是否主线
    if "主线" in act_type:
        ch_match = re.search(r"第(\d+)章", name)
        if ch_match:
            ch_num = int(ch_match.group(1))
            phase = chapter_number_to_phase(ch_num)
            return PhaseInferenceResult(phase, f"主线第{ch_num}章 → {phase}", "high")

    # 支线故事 — 用名称关键词推断
    if "支线故事" in act_type:
        for phase, keywords in CLUSTER_KEYWORDS.items():
            for kw in keywords:
                if kw in name:
                    return PhaseInferenceResult(phase, f"支线故事名称含'{kw}' → {phase}", "low")

    return None


# ──────────────────────────────────────────────
# 统一推断入口
# ──────────────────────────────────────────────


def infer_phase(
    text: str,
    chapter: str = "",
    operator_name: str = "",
    all_texts: list[str] | None = None,
    interactive: bool = False,
    profile: "PhaseProfile | None" = None,
) -> PhaseInferenceResult:
    """统一时期推断入口（旧接口，保留兼容）

    新代码请直接用 :func:`infer_phase_ensemble`：它带证据分层与 ``phase_scope``。
    这里仍按「高优先级先命中」的老语义返回，唯一变化是接受 ``profile``——
    行内无证据时用档案归属兜底，而不是直接 unknown。

    Args:
        text: 单条对话文本
        chapter: 章节/页面名
        operator_name: 干员页面名（用于查 PRTS 分类）
        all_texts: 所有对话文本列表（用于聚类 fallback）
        interactive: 是否启用交互式 CLI fallback
        profile: 角色级时期档案（可选）
    """
    # 优先级 1-2：内容匹配
    result = infer_phase_from_content(text)
    if result:
        return result

    # 优先级 5：章节代码映射（快速路径，不依赖网络）
    if chapter:
        result = infer_phase_from_chapter_code(chapter)
        if result:
            return result

    # 优先级 3：活动元数据
    if chapter:
        result = infer_phase_from_activity_meta(chapter)
        if result:
            return result

    # 优先级 6：内容聚类 fallback
    if all_texts:
        result = infer_phase_from_content_cluster(all_texts)
        if result:
            return result

    # 优先级 7：交互式 CLI
    if interactive:
        result = _interactive_fallback(text, chapter, operator_name)
        if result:
            return result

    # 优先级 8：角色级时期档案（语料归属）
    if profile is not None and profile.primary_phase != "unknown":
        result = PhaseInferenceResult(profile.primary_phase, f"语料归属: {profile.source}", profile.confidence)
        result.phase_scope = "corpus"
        result.candidates = list(profile.candidates)
        return result

    # 最终兜底
    return PhaseInferenceResult("unknown", "所有推断方法均失败", "low")


# ──────────────────────────────────────────────
# 多证据融合推断（升级新增）
# ──────────────────────────────────────────────

# 各证据层级的权重
# v3.7.0：新增 operator_default（干员默认时期，作为先验参与投票）与 strong_marker
# （行级强时期标记）。on_operator_category 在旧版只定义了权重却从未投票。
_EVIDENCE_WEIGHTS = {
    "content_regex": 3.0,  # 正则匹配：最精确
    "strong_marker": 2.5,  # 行级强时期标记：专有名词
    "content_keyword": 2.0,  # 关键词匹配：较精确
    "activity_meta": 2.0,  # 活动元数据：可靠
    "corpus_profile": 2.0,  # 角色级时期档案（档案时间线 + 现时锚点）：语料级
    "operator_default": 1.5,  # 干员默认时期（PRTS 分类/阵营）：先验而非证据
    "chapter_code": 1.0,  # 章节代码：快速但可能粗糙
    "content_cluster": 0.5,  # 内容聚类：语料级统计倾向
}

# 只算「证据」、不算先验的层：决定置信度时用
_PRIOR_SOURCES = frozenset({"operator_default", "content_cluster", "corpus_profile"})


def infer_phase_ensemble(
    text: str,
    chapter: str = "",
    operator_name: str = "",
    all_texts: list[str] | None = None,
    default_phase: str | None = None,
    profile: "PhaseProfile | None" = None,
) -> PhaseInferenceResult:
    """多证据融合时期推断（行级）

    收集所有可用层级的证据，加权投票选时期；证据之间不一致时，
    权重更高的证据胜出，并如实降级置信度。

    置信度口径：
    - 行内证据（正则/强标记/章节/活动）权重为 0 时，结论只来自**语料级归属**
      （角色档案时间线 / 干员默认时期 / 语料聚类）。此时：
        * 有 ``profile``（档案里能定位到现时时期）→ 用档案置信度（medium/low），
          ``phase_scope="corpus"`` —— 这是「这个角色整体处在该时期」，不是「这句证明了时期」
        * 只有默认值 → ``low`` + ``phase_scope="prior"``
    - 行内证据胜出且权重 ≥3 且占比 ≥0.5 → high，``phase_scope="line"``
    - 行内证据胜出但较弱 → medium，``phase_scope="line"``

    Args:
        text: 单条对话文本
        chapter: 章节/页面名
        operator_name: 干员页面名（保留参数，分类查询由调用方注入 default_phase）
        all_texts: 所有对话文本列表（语料级聚类先验）
        default_phase: 干员默认时期（来自 PRTS 分类、阵营或常量表）
        profile: 角色级时期档案（由 :func:`infer_phase_profile` 生成）

    Returns:
        PhaseInferenceResult（附带 evidence / votes / phase_scope 详情）
    """
    text = text if isinstance(text, str) else ""
    chapter = chapter if isinstance(chapter, str) else ""
    votes: dict[str, float] = {}
    evidence_votes: dict[str, float] = {}  # 只累计行内证据（不含先验）
    evidence: list[dict] = []
    evidence_weight = 0.0  # 只累计行内证据

    def _add(source: str, phase: str, detail: str, weight: float) -> None:
        nonlocal evidence_weight
        votes[phase] = votes.get(phase, 0) + weight
        if source not in _PRIOR_SOURCES:
            evidence_weight += weight
            evidence_votes[phase] = evidence_votes.get(phase, 0) + weight
        evidence.append(
            {
                "source": source,
                "phase": phase,
                "detail": detail,
                "weight": weight,
            }
        )

    # 证据2先算：行级强时期标记（专有名词）。下面的内容匹配要避开它，
    # 否则「巴别塔」这类词会被强标记和关键词各计一次，单条短句直接冲上 high。
    strong_hits = _strong_marker_hits(text)
    for phase, kws in strong_hits.items():
        _add("strong_marker", phase, f"强标记: {', '.join(kws[:5])}", _EVIDENCE_WEIGHTS["strong_marker"])

    # 证据1：内容正则/关键词匹配（已由强标记命中的时期不重复计关键词票）
    content_result = infer_phase_from_content(text)
    if content_result:
        duplicated = content_result.phase in strong_hits and "关键词" in content_result.source
        if not duplicated:
            weight_key = "content_regex" if "正则" in content_result.source else "content_keyword"
            _add(weight_key, content_result.phase, content_result.source, _EVIDENCE_WEIGHTS[weight_key])

    # 证据3：章节代码映射
    if chapter:
        chapter_result = infer_phase_from_chapter_code(chapter)
        if chapter_result:
            _add("chapter_code", chapter_result.phase, chapter_result.source, _EVIDENCE_WEIGHTS["chapter_code"])

    # 证据4：活动元数据（只用缓存，不发起网络请求）
    if chapter:
        for activity, phase in ACTIVITY_PHASE_MAP.items():
            if activity in chapter:
                _add("activity_meta", phase, f"活动名称映射: {activity}", _EVIDENCE_WEIGHTS["activity_meta"])
                break

    # 证据5：角色级时期档案（语料级归属，不是行内证据）
    if profile is not None and profile.primary_phase != "unknown":
        _add(
            "corpus_profile",
            profile.primary_phase,
            profile.source or f"档案时期档案: {profile.primary_phase}",
            _EVIDENCE_WEIGHTS["corpus_profile"],
        )

    # 证据6：干员默认时期（先验）
    if default_phase and default_phase != "unknown":
        _add("operator_default", default_phase, f"干员默认时期: {default_phase}", _EVIDENCE_WEIGHTS["operator_default"])

    # 证据7：语料级聚类（先验）
    if all_texts:
        cluster_result = infer_phase_from_content_cluster(all_texts)
        if cluster_result:
            _add("content_cluster", cluster_result.phase, cluster_result.source, _EVIDENCE_WEIGHTS["content_cluster"])

    if not votes:
        return PhaseInferenceResult("unknown", "无证据", "low")

    # 裁决顺序：行内证据优先，先验只做兜底。
    # 3.8.0 修的真实 bug：W 的「特蕾西娅」是 2.5 的强标记，却被
    # 「档案时间线 2.0 + 默认时期 1.5 = 3.5」压掉，结果一条明确提到
    # 巴别塔时期的台词被判成 rhodes —— 证据输给了归属。
    # 因此权重不跨层相加：只要行内证据够强（≥ 内容关键词档 2.0），
    # 就直接在行内证据里选赢家；行内证据只有章节代码这类弱信号（1.0）时，
    # 才退回「行内 + 先验」合并投票。
    line_winner = (
        max(evidence_votes, key=lambda p: (evidence_votes[p], -PHASE_SORT_INDEX.get(p, len(PHASE_SORT_INDEX))))
        if evidence_votes
        else None
    )
    if line_winner is not None and evidence_votes[line_winner] >= _EVIDENCE_WEIGHTS["content_keyword"]:
        best_phase = line_winner
    else:
        best_phase = max(votes, key=lambda p: (votes[p], -PHASE_SORT_INDEX.get(p, len(PHASE_SORT_INDEX))))
    # 置信度只看「行内证据」：先验（干员默认/语料聚类/档案归属）可以让结论更可信，
    # 但不能把一条弱证据凑到 high。旧实现用含先验的加权票判档，
    # 导致「关键词 2.0 + 默认 1.5 = 3.5」被判 high。
    best_evidence = evidence_votes.get(best_phase, 0.0)
    ratio = best_evidence / evidence_weight if evidence_weight > 0 else 0
    winning_sources = {e["source"] for e in evidence if e["phase"] == best_phase and e["source"] not in _PRIOR_SOURCES}

    # 来源描述分三类：行内证据 / 语料归属 / 纯先验，
    # 让下游 phase_source 一眼看出这条时期是判断出来的、归属来的，还是分配的。
    label_map = {
        "content_regex": "内容正则",
        "content_keyword": "内容关键词",
        "strong_marker": "强标记",
        "activity_meta": "活动映射",
        "chapter_code": "章节代码",
        "operator_default": "干员默认",
        "content_cluster": "语料聚类",
        "corpus_profile": "档案时间线",
    }
    winner_evidence = [e for e in evidence if e["phase"] == best_phase]

    scope = "line"
    if evidence_weight == 0 or best_evidence == 0:
        # 只有先验/语料归属：这是「归属」，不是「证据」
        contest = [
            e for e in winner_evidence if e["source"] in ("corpus_profile", "operator_default", "content_cluster")
        ]
        prior = max(contest, key=lambda e: e["weight"]) if contest else max(winner_evidence, key=lambda e: e["weight"])
        has_profile = profile is not None and profile.primary_phase == best_phase
        if has_profile and profile is not None:
            confidence = profile.confidence if profile.confidence in ("medium", "low") else "low"
            scope = "corpus"
        elif prior["source"] == "content_cluster":
            confidence = "low"
            scope = "corpus"
        else:
            confidence = "low"
            scope = "prior"
        prior_label = label_map.get(prior["source"], prior["source"])
        scope_label = "语料归属" if scope == "corpus" else "先验归属"
        source_desc = f"{scope_label}({prior_label}): {prior['detail']}"
    elif ratio >= 0.5 and (best_evidence >= 3.0 or (best_evidence >= 2.5 and len(winning_sources) >= 2)):
        # 正则（3.0）单独命中已足够精确；2.5 档（强标记）需要第二个独立来源印证
        confidence = "high"
        top = max(
            (e for e in winner_evidence if e["source"] not in _PRIOR_SOURCES),
            key=lambda e: e["weight"],
        )
        vote_summary = ", ".join(f"{p}:{w:.1f}" for p, w in sorted(votes.items(), key=lambda x: -x[1]))
        source_desc = (
            f"多证据融合[{label_map.get(top['source'], top['source'])}] {top['detail']} ({vote_summary} → {best_phase})"
        )
    elif best_evidence >= 2.0:
        confidence = "medium"
        top = max(
            (e for e in winner_evidence if e["source"] not in _PRIOR_SOURCES),
            key=lambda e: e["weight"],
        )
        source_desc = f"行内证据[{label_map.get(top['source'], top['source'])}]: {top['detail']} → {best_phase}"
    else:
        confidence = "low"
        top = max(
            (e for e in winner_evidence if e["source"] not in _PRIOR_SOURCES),
            key=lambda e: e["weight"],
        )
        source_desc = f"弱证据[{label_map.get(top['source'], top['source'])}]: {top['detail']} → {best_phase}"

    # 一句台词命中多个时期的强标记 = 这句话自己跨越了时期（「在切尔诺伯格，赦罪师带走了她」）。
    # 此时无论取哪个时期都只是「并列里排前面」，必须降为 low，否则下游会把
    # 一条跨时期台词当成某一时期的铁证。
    conflict_strong = len(strong_hits) > 1 and best_phase in strong_hits
    if conflict_strong:
        confidence = "low"
        source_desc = f"时期冲突[{best_phase}]: 同时命中 {'/'.join(sorted(strong_hits))} → 取时序靠前者，不作定论"

    result = PhaseInferenceResult(best_phase, source_desc, confidence)
    result.evidence = evidence
    result.votes = votes
    result.phase_scope = scope
    result.candidates = list(profile.candidates) if profile is not None else []
    return result


FACTION_PHASE_MAP: dict[str, str] = {
    "巴别塔": "babel",
    "罗德岛": "rhodes",
    "整合运动": "integration",
}

# 句末/句中标点：把档案正文切成句子，用于「现时锚点」定位
_SENTENCE_SPLIT = re.compile(r"[。！？!?；;\n]")


def _split_sentences(text: str) -> list[str]:
    """按中英文句读切句（空句丢弃）"""
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]


def extract_phase_timeline(texts: list[str]) -> list[str]:
    """按文本出现顺序抽取时期序列（履历定位，不是归属判定）

    W 的档案写着「卡兹戴尔内战 → 加入整合运动 → 与罗德岛合作至今」，
    这份序列比任何单一时期标签都更接近事实。旧实现只输出一个 ``phase``，
    等于把「跨三个时期」压成「一个时期」，然后被下游当成定论。

    Args:
        texts: 档案/语音文本列表（顺序即叙事顺序）

    Returns:
        去重后的时期 id 列表，按首次出现顺序；同一句内按 PHASE_ORDER 排序
    """
    timeline: list[str] = []
    for text in texts:
        if not text:
            continue
        for sentence in _split_sentences(text):
            hits = [phase for phase, cues in PHASE_TIMELINE_CUES.items() if any(cue in sentence for cue in cues)]
            # 同一句里按剧情时序排，避免「罗德岛…巴别塔」这种倒序
            for phase in sorted(hits, key=lambda p: PHASE_SORT_INDEX.get(p, len(PHASE_SORT_INDEX))):
                if phase not in timeline:
                    timeline.append(phase)
    return timeline


def _current_phase_from_texts(texts: list[str], subject: str = "") -> tuple[str | None, str]:
    """用「现时锚点」定位角色的当前时期

    只看含「至今 / 如今 / 目前 / 现」等词的句子；同一句里若出现多个时期线索，
    取时序最晚的那个（「从整合运动到罗德岛，并持续至今」→ rhodes）。

    ``subject``（角色名/代号）非空时，句子必须提到该角色才采信：
    干员档案里常夹着**他人旁白**，例如特蕾西娅档案中「可是时至今日，罗德岛已经
    不可能再完全置身事外」是凯尔希的评述，用它定位会把已故角色判成罗德岛现时。

    Returns:
        (时期 id 或 None, 证据句子片段)
    """
    for text in texts:
        for sentence in _split_sentences(text):
            if not any(cue in sentence for cue in CURRENT_PHASE_CUES):
                continue
            if subject and subject not in sentence:
                continue
            hits = [phase for phase, cues in PHASE_TIMELINE_CUES.items() if any(cue in sentence for cue in cues)]
            if hits:
                best = max(hits, key=lambda p: PHASE_SORT_INDEX.get(p, -1))
                return best, sentence[:60]
    return None, ""


class PhaseProfile:
    """角色级时期档案：主时期 + 履历时间线 + 证据强度

    ``primary_phase`` 回答「角色现在处于哪个时期」，
    ``candidates`` 回答「角色经历过哪些时期」，``scope`` 说明这份结论的粒度
    （corpus = 整份语料级归属，不是某句台词的证据）。
    """

    def __init__(
        self,
        primary_phase: str = "unknown",
        candidates: list[str] | None = None,
        confidence: str = "low",
        source: str = "",
        scope: str = "corpus",
    ):
        self.primary_phase = primary_phase
        self.candidates = candidates or []
        self.confidence = confidence
        self.source = source
        self.scope = scope

    def to_dict(self) -> dict:
        return {
            "primary_phase": self.primary_phase,
            "candidates": list(self.candidates),
            "confidence": self.confidence,
            "source": self.source,
            "scope": self.scope,
        }


def infer_phase_profile(
    operator_data: dict | None,
    default_phase: str | None = None,
) -> PhaseProfile:
    """从干员档案推断角色级时期档案（离线可用，不联网）

    优先级：
    1. 现时锚点句（「持续至今」「如今」）→ 当前时期，medium
    2. 阵营（faction）→ 与时间线末位一致时 medium，否则 low
    3. 时间线末位 → low（跨时期且无当前锚点）
    4. 外部默认值 → low（prior）

    Args:
        operator_data: game_data_parser 输出（含 archives / voice_lines / faction）
        default_phase: 外部已推断的默认时期（PRTS 分类等），仅作最后兜底
    """
    data = operator_data if isinstance(operator_data, dict) else {}
    texts: list[str] = []
    archives = data.get("archives")
    if isinstance(archives, list):
        for item in archives:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                texts.append(item["text"])
    if not texts:
        voices = data.get("voice_lines")
        if isinstance(voices, list):
            texts = [v.get("text", "") for v in voices if isinstance(v, dict)]

    timeline = extract_phase_timeline(texts)
    subject = str(data.get("name_zh") or data.get("name_en") or "")
    current, evidence = _current_phase_from_texts(texts, subject)

    faction = str(data.get("faction", "") or data.get("所属势力", ""))
    faction_result = infer_phase_from_faction(faction)
    faction_phase = faction_result.phase if faction_result else None

    candidates = list(timeline)
    # 归档归属（faction=罗德岛）不写进履历：它只说明「这个干员挂在罗德岛名下」，
    # 如果混进 candidates，下方「无现时锚点 → 取起源期」就会把罗德岛当成起源期，
    # 反而把已故/离舰角色判成 rhodes。
    archival_faction = faction_phase == "rhodes"
    if faction_phase and faction_phase != "unknown" and not archival_faction and faction_phase not in candidates:
        candidates.append(faction_phase)
    candidates.sort(key=lambda p: PHASE_SORT_INDEX.get(p, len(PHASE_SORT_INDEX)))

    chain = "→".join(candidates) if candidates else "无"

    if current:
        return PhaseProfile(
            current,
            candidates,
            "medium",
            f"现时描述「{evidence}」→ {current}（履历: {chain}）",
        )

    # 干员档案默认挂在罗德岛，faction=罗德岛 只是归档归属，不说明角色处于哪个时期。
    # 没有现时锚点时用它当主时期，会把已故/离舰角色都判成「罗德岛现时」。
    if faction_phase and faction_phase != "unknown" and not archival_faction:
        # 阵营与履历末位一致才算「当前归属」；不一致说明阵营是旧关系
        same_tail = not candidates or candidates[-1] == faction_phase
        return PhaseProfile(
            faction_phase,
            candidates or [faction_phase],
            "medium" if same_tail and len(candidates) <= 1 else "low",
            f"阵营「{faction}」→ {faction_phase}（履历: {chain}）",
        )

    if candidates:
        # 无现时锚点又跨多个时期：取**起源期**作为人格来源，并如实说明这是低置信判断
        origin = candidates[0]
        return PhaseProfile(
            origin,
            candidates,
            "low",
            f"履历跨 {len(candidates)} 个时期（{chain}），无现时锚点，取起源期 {origin}",
        )

    fallback = default_phase or "unknown"
    return PhaseProfile(
        fallback,
        [fallback] if fallback != "unknown" else [],
        "low",
        f"无档案证据，沿用默认值 {fallback}",
        scope="prior",
    )


def infer_phase_from_faction(faction: str) -> PhaseInferenceResult | None:
    """从所属势力推断时期（本地、不联网）

    跳过“原巴别塔 / 前罗德岛 / 原属XX”这类历史归属前缀，优先匹配现属势力
    （例如“原巴别塔成员，现罗德岛”应判给罗德岛而非巴别塔）；若文本只提了历史
    归属（如“原巴别塔成员”），仍回退采用该势力作为参考。

    这是离线场景下唯一可用的默认时期来源：``--skip-fetch`` 或网络不可达时，
    PRTS 分类标签查不到，operator_data 里的 faction 仍在。
    """
    if not faction:
        return None

    def _is_former_at(text: str, start: int) -> bool:
        prefix = text[max(0, start - 3) : start]
        return any(prefix.endswith(marker) for marker in ("原属", "前属", "原任", "曾任", "原", "前"))

    former_fallback: tuple[str, PhaseInferenceResult] | None = None
    # 按势力名在字符串中首次出现的位置遍历，保证优先尊重文本里的主现属势力顺序
    occurrences: list[tuple[int, str, str]] = []
    for key, phase in FACTION_PHASE_MAP.items():
        for m in re.finditer(re.escape(key), faction):
            occurrences.append((m.start(), key, str(phase)))
    occurrences.sort(key=lambda item: item[0])

    for pos, key, phase in occurrences:
        result = PhaseInferenceResult(phase, f"阵营信息: '{faction}' → {phase}", "medium")
        if _is_former_at(faction, pos):
            if former_fallback is None:
                former_fallback = (key, result)
            continue
        result.source = f"阵营信息（现属）: '{faction}' → {phase}"
        return result

    if former_fallback is not None:
        key, result = former_fallback
        result.source = f"阵营信息（仅提及原属势力 {key}）: '{faction}' → {result.phase}"
        return result
    return None


def infer_default_phase_for_operator(
    operator_name: str,
    operator_data: dict | None = None,
) -> PhaseInferenceResult:
    """推断干员的默认时期（用于语音行标注）

    优先级：
    1. PRTS 分类标签
    2. operator_data 中的阵营信息
    3. 内容聚类（使用语音行内容）
    4. 交互式 CLI

    Args:
        operator_name: 干员页面名（如 "W", "魔王"）
        operator_data: game_data_parser 输出（可选）
    """
    # 优先级 1：PRTS 分类标签
    result = infer_phase_from_operator_categories(operator_name)
    if result and result.confidence != "low":
        return result

    # 备选：从 operator_data 的阵营信息推断
    if operator_data:
        faction_result = infer_phase_from_faction(
            str(operator_data.get("faction", "") or operator_data.get("所属势力", ""))
        )
        if faction_result:
            return faction_result

        # 使用语音行内容聚类
        raw_voices = operator_data.get("voice_lines") or []
        voices = raw_voices if isinstance(raw_voices, list) else []
        voice_texts = [vl.get("text", "") for vl in voices if isinstance(vl, dict) and isinstance(vl.get("text"), str)]
        if voice_texts:
            result = infer_phase_from_content_cluster(voice_texts)
            if result:
                return result

    # 如果 PRTS 分类给了 low confidence 结果，仍然返回
    if result:
        return result

    return PhaseInferenceResult("unknown", f"无法推断 {operator_name} 的默认时期", "low")


def _interactive_fallback(text: str, chapter: str, operator_name: str) -> PhaseInferenceResult | None:
    """交互式 CLI fallback — 当自动推断全部失败时提示用户"""
    if not sys.stdin.isatty():
        return None

    print("\n[时期推断] 无法自动推断时期:")
    print(f"  对话: {text[:50]}...")
    if chapter:
        print(f"  章节: {chapter}")
    if operator_name:
        print(f"  干员: {operator_name}")
    print(f"  可选时期: {', '.join(PHASE_ORDER)}")

    try:
        user_input = input("  请输入时期 (留空=unknown): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return None

    if user_input in PHASE_ORDER:
        return PhaseInferenceResult(user_input, "用户手动指定", "high")

    return None


# ──────────────────────────────────────────────
# 推断报告
# ──────────────────────────────────────────────


def generate_inference_report(
    results: list[dict],
) -> dict:
    """生成时期推断报告

    Args:
        results: 推断结果列表，每条包含 phase, source, confidence

    Returns:
        报告 dict，包含统计和建议
    """
    total = len(results)
    by_phase: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_confidence: dict[str, int] = {}
    unknown_count = 0

    for r in results:
        phase = r.get("phase", "unknown")
        source = r.get("source", "unknown")
        confidence = r.get("confidence", "unknown")

        by_phase[phase] = by_phase.get(phase, 0) + 1
        by_source[source] = by_source.get(source, 0) + 1
        by_confidence[confidence] = by_confidence.get(confidence, 0) + 1

        if phase == "unknown":
            unknown_count += 1

    unknown_pct = (unknown_count / total * 100) if total > 0 else 0

    # 建议（文案只用 GBK 可编码字符：警告 emoji 在中文 Windows 控制台会 UnicodeEncodeError）
    suggestions = []
    if unknown_pct > 50:
        suggestions.append(
            f"[!]  {unknown_pct:.0f}% 的数据时期为 unknown，建议：\n"
            "   1. 检查角色相关活动是否在 CHAPTER_PHASE_MAP 中\n"
            "   2. 运行 context_annotator.py --interactive 启用交互式推断\n"
            "   3. 在 knowledge.md 中补充更详细的时间线"
        )
    if by_confidence.get("low", 0) > total * 0.3:
        suggestions.append(f"[!]  {by_confidence.get('low', 0)} 条推断置信度为 low，建议审查推断结果")

    return {
        "total_lines": total,
        "phase_distribution": by_phase,
        "source_distribution": by_source,
        "confidence_distribution": by_confidence,
        "unknown_pct": round(unknown_pct, 1),
        "suggestions": suggestions,
    }


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def main():
    import argparse

    import cli

    parser = argparse.ArgumentParser(description="时期自动推断引擎")
    parser.add_argument("--operator", help="干员名（查询 PRTS 分类推断默认时期）")
    parser.add_argument("--chapter", help="章节名（推断章节时期）")
    parser.add_argument("--text", help="对话文本（推断单条时期）")
    parser.add_argument("--context-json", help="context.json 路径（生成推断报告）")
    args = parser.parse_args()

    if not (args.operator or args.chapter or args.text or args.context_json):
        parser.error("请至少指定 --operator / --chapter / --text / --context-json 之一")

    if args.operator:
        cli.safe_print(f"推断干员 '{args.operator}' 的默认时期...")
        result = infer_default_phase_for_operator(args.operator)
        cli.safe_print(f"  时期: {result.phase}")
        cli.safe_print(f"  来源: {result.source}")
        cli.safe_print(f"  置信度: {result.confidence}")

    if args.chapter:
        cli.safe_print(f"推断章节 '{args.chapter}' 的时期...")
        result = infer_phase("", chapter=args.chapter)
        cli.safe_print(f"  时期: {result.phase}")
        cli.safe_print(f"  来源: {result.source}")
        cli.safe_print(f"  置信度: {result.confidence}")

    if args.text:
        cli.safe_print(f"推断对话时期: '{args.text[:30]}...'")
        result = infer_phase(args.text, chapter=args.chapter or "")
        cli.safe_print(f"  时期: {result.phase}")
        cli.safe_print(f"  来源: {result.source}")
        cli.safe_print(f"  置信度: {result.confidence}")

    if args.context_json:
        import cli as _cli

        ctx = _cli.load_input_json(args.context_json)
        if not isinstance(ctx, dict):
            parser.error("--context-json 指向的文件内容不是 JSON 对象")
        results = []
        raw_lines = ctx.get("annotated_lines", [])
        for line in raw_lines if isinstance(raw_lines, list) else []:
            if not isinstance(line, dict):
                continue
            ctx_obj = line.get("context")
            if isinstance(ctx_obj, dict):
                phase = str(ctx_obj.get("phase") or "unknown")
                conf = str(ctx_obj.get("phase_confidence") or line.get("phase_confidence") or "unknown")
                src = str(ctx_obj.get("phase_source") or line.get("phase_source") or "existing")
            else:
                phase = "unknown"
                conf = "unknown"
                src = "existing"
            results.append({"phase": phase, "source": src, "confidence": conf})
        report = generate_inference_report(results)
        cli.safe_print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
