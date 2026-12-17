#!/usr/bin/env python3
"""
语境标注器 — 将所有原始数据统一标注为语境化数据模型

这是整个升级架构的枢纽组件。它把 game_data_parser 的档案数据、
story_extractor 的剧情数据、语音数据合并，统一标注后输出 context.json。

下游所有工具（fingerprint / relationship / speech_act / temporal_slicer）
都消费这一份标注数据，不再各自处理原始文本。

用法：
    # 基本用法：合并 PRTS 数据 + 剧情数据
    python3 context_annotator.py \
      --operator-json /tmp/operator_data.json \
      --knowledge-md operators/te-lei-xi-ya/knowledge.md \
      --output operators/te-lei-xi-ya/context.json

    # 加入剧情数据
    python3 context_annotator.py \
      --operator-json /tmp/operator_data.json \
      --story-json /tmp/story_ch8.json --story-json /tmp/story_ch10.json \
      --knowledge-md operators/te-lei-xi-ya/knowledge.md \
      --output operators/te-lei-xi-ya/context.json

输出：context.json（语境化数据模型，详见文档）
"""

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from constants import (
    OPERATOR_DEFAULT_PHASE,
    PHASE_KEYWORDS,
    PHASE_LABEL_MAP,
    PHASE_ORDER,
    PHASE_PATTERNS,
    TIMELINE_RE,
    VOICE_INTERLOCUTOR_MAP,
    VOICE_SITUATION_MAP,
)
from shared_utils import (
    atomic_write_json,
    read_text_utf8,
    setup_logging,
    validate_context,
    validate_path,
)

logger = setup_logging("context_annotator")

# 导入自动推断引擎（可选依赖：缺失时退化为基础时期推断）
try:
    from phase_inferrer import (
        PhaseInferenceResult,  # noqa: F401  (re-exported for downstream consumers)
        PhaseProfile,
        generate_inference_report,
        infer_default_phase_for_operator,
        infer_phase_ensemble,
        infer_phase_from_content,  # noqa: F401  (对外保留的推断 API)
        infer_phase_from_content_cluster,  # noqa: F401  (对外保留的推断 API)
        infer_phase_from_faction,
        infer_phase_profile,
    )

    HAS_PHASE_INFERRER = True
except ImportError:
    HAS_PHASE_INFERRER = False
    PhaseProfile = None  # type: ignore[assignment,misc]

# 自动推断缓存（使用 lru_cache 限制大小，避免重复查询 PRTS）
from functools import lru_cache as _lru_cache

# ──────────────────────────────────────────────
# 安全工具（委托给 shared_utils）
# ──────────────────────────────────────────────


def _validate_path(path: str) -> str:
    """验证文件路径是否在允许范围内，防止路径遍历攻击"""
    validated: str = validate_path(path)
    return validated


# ──────────────────────────────────────────────
# 加载函数
# ──────────────────────────────────────────────


def load_operator_data(path: str) -> dict[str, Any]:
    """加载 game_data_parser 的输出"""
    safe_path = _validate_path(path)
    data: dict[str, Any] = json.loads(read_text_utf8(safe_path))
    return data


def load_story_data(path: str) -> list[dict[str, Any]]:
    """加载 story_extractor 的输出"""
    safe_path = _validate_path(path)
    data: dict[str, Any] = json.loads(read_text_utf8(safe_path))
    dialogues: list[dict[str, Any]] = data.get("dialogues", [])
    return dialogues


def load_timeline(knowledge_path: str | None) -> list[dict[str, Any]]:
    """从 knowledge.md 中提取时间线定义

    使用 PHASE_LABEL_MAP 将中文时期标签（如"早期"、"巴别塔时期"）映射为
    规范化英文 id（如 "early"、"babel"），确保 timeline[].id 与
    annotated_lines[].context.phase 值一致，使下游 temporal_slicer 的
    跨期比较能正确匹配。

    ``knowledge_path`` 为空、文件不存在或没有标准时间线格式时返回空列表：
    时间线是角色特有信息，不能回填其他角色的默认分期。

    knowledge.md 是**可选**输入（pipeline 的设计是「不存在时照常标注，仅
    timeline 为空」），因此这里对「读不出来」一律降级为空 + 告警，而不是
    让整个 annotate 步骤在做完昂贵工作后崩掉。旧实现只捕获 FileNotFoundError，
    路径不在白名单（ValueError）或文件不可读/是目录（OSError）都会抛 traceback。
    """
    if not knowledge_path:
        return []
    try:
        safe_path = _validate_path(knowledge_path)
        text = read_text_utf8(safe_path)
    except FileNotFoundError:
        return []
    except (ValueError, OSError) as exc:
        logger.warning("knowledge.md 不可用（%s），不加载时间线：%s", knowledge_path, exc)
        return []

    timeline: list[dict[str, Any]] = []
    for match in TIMELINE_RE.finditer(text):
        label = match.group(3).strip()
        # 通过 PHASE_LABEL_MAP 将中文标签映射为英文 id
        phase_id = PHASE_LABEL_MAP.get(label, label.replace(" ", "_").lower())
        timeline.append({"id": phase_id, "label": label, "range": f"{match.group(1)}-{match.group(2)}", "summary": ""})

    return timeline


# ──────────────────────────────────────────────
# 标注函数
# ──────────────────────────────────────────────


def _infer_line_phase(
    text: str,
    default_phase: str = "unknown",
    all_texts: list[str] | None = None,
    profile: Any = None,
) -> tuple[str, str, str, str]:
    """单条台词的时期推断，返回 (phase, source, confidence, scope)

    行级证据（正则 / 强时期标记 / 章节）优先；干员默认时期与语料聚类只作先验。
    ``scope`` 说明结论粒度：
      - ``line``   这条台词自身有证据
      - ``corpus`` 只有角色级语料归属（档案时间线），不是这句台词的证据
      - ``prior``  只有默认值/常量表分配
    """
    if HAS_PHASE_INFERRER:
        result = infer_phase_ensemble(
            text,
            all_texts=all_texts,
            default_phase=default_phase,
            profile=profile,
        )
        if result.phase != "unknown":
            return result.phase, result.source, result.confidence, getattr(result, "phase_scope", "line")

    # 无 phase_inferrer（或全部失败）时的本地兜底
    for pattern, phase_id in PHASE_PATTERNS:
        if pattern.search(text):
            return phase_id, "本地正则匹配", "high", "line"
    for phase_id, keywords in PHASE_KEYWORDS.items():
        matched = [kw for kw in keywords if kw in text]
        if matched:
            return phase_id, f"本地关键词匹配: {', '.join(matched)}", "medium", "line"
    if default_phase and default_phase != "unknown":
        return default_phase, f"默认时期({default_phase})", "low", "prior"
    return "unknown", "所有推断方法均失败", "low", "prior"


def annotate_voice_line(
    line: dict[str, Any],
    index: int,
    default_phase: str = "unknown",
    all_voice_texts: list[str] | None = None,
    profile: Any = None,
) -> dict[str, Any]:
    """标注单条语音行

    Args:
        default_phase: 当内容无法推断时期时使用的默认时期
            优先使用 phase_inferrer 自动推断
        all_voice_texts: 所有语音行文本（用于内容聚类 fallback）
        profile: 角色级时期档案（档案时间线），用于语料归属兜底
    """
    # game_data_parser 输出字段名为 "label"，兼容旧格式 "title"
    title = line.get("label") or line.get("title", "")
    text = line.get("text", "")

    # 推断对话对象：标题映射优先，仅标题未命中时才从内容推断称呼
    interlocutor = None
    title_matched = False
    for key, val in VOICE_INTERLOCUTOR_MAP.items():
        if key in title:
            interlocutor = val
            title_matched = True
            break
    if not title_matched:
        inferred_interlocutor = infer_interlocutor_from_content(text)
        if inferred_interlocutor:
            interlocutor = inferred_interlocutor

    # 推断场景类型：标题 + 内容关键词 + 对话对象多信号融合
    situation = classify_situation_v2(title, text, interlocutor)

    # 推断时期 — 多证据融合（行级证据优先，干员默认时期/语料聚类只作先验）
    phase, inference_source, inference_confidence, phase_scope = _infer_line_phase(
        text, default_phase, all_voice_texts, profile
    )

    result = {
        "id": f"V{index:03d}",
        "text": text,
        "source": "voice",
        "source_detail": title,
        "context": {
            "phase": phase,
            "phase_source": inference_source,
            "phase_confidence": inference_confidence,
            "phase_scope": phase_scope,
            "scene": title,
            "interlocutor": interlocutor,
            "preceding_event": "",
            "situation_type": situation,
        },
        "speech_acts": [],  # 由 speech_act_analyzer 填充
        "emotion": {},  # 由情感分析填充
    }
    # 内部字段：推断记录（不输出到最终 JSON，仅用于报告）
    result["_inference_source"] = inference_source
    result["_inference_confidence"] = inference_confidence
    result["_inference_scope"] = phase_scope
    return result


def annotate_story_line(
    line: dict[str, Any], index: int, default_phase: str = "unknown", profile: Any = None
) -> dict[str, Any]:
    """标注单条剧情对话行

    剧情行自带 ``phase``（story_extractor 依据章节/场景推断）时以元数据为准，
    否则和语音行走同一套多证据融合，避免剧情行一律 unknown 变成不可复核的黑盒。
    """
    metadata_phase = line.get("phase", "unknown")
    text = line.get("text", "")
    if metadata_phase and metadata_phase != "unknown":
        phase = metadata_phase
        phase_source = "剧情元数据(story_extractor)"
        phase_confidence = "high"
        phase_scope = "line"
    else:
        phase, phase_source, phase_confidence, phase_scope = _infer_line_phase(text, default_phase, None, profile)

    result = {
        "id": f"S{index:03d}",
        "text": text,
        "source": "story",
        "source_detail": line.get("scene", ""),
        "context": {
            "phase": phase,
            "phase_source": phase_source,
            "phase_confidence": phase_confidence,
            "phase_scope": phase_scope,
            "scene": line.get("scene", ""),
            "interlocutor": line.get("reply_to"),
            "preceding_event": "",
            "situation_type": line.get("situation_type", "casual"),
        },
        "narration": line.get("narration", []),
        "speech_acts": [],
        "emotion": {},
    }
    result["_inference_source"] = phase_source
    result["_inference_confidence"] = phase_confidence
    result["_inference_scope"] = phase_scope
    return result


def annotate_archive_text(archive_text: str, index: int) -> dict[str, Any]:
    """标注档案段落（作为背景知识，不参与对话分析）"""
    return {
        "id": f"A{index:03d}",
        "text": archive_text,
        "source": "archive",
        "source_detail": f"档案#{index + 1}",
        "context": {
            "phase": "unknown",
            "scene": "档案",
            "interlocutor": None,
            "preceding_event": "",
            "situation_type": "casual",
        },
        "speech_acts": [],
        "emotion": {},
    }


# ──────────────────────────────────────────────
# 场景分类增强（升级新增）
# ──────────────────────────────────────────────

# 内容级场景关键词
_CONTENT_SITUATION_KEYWORDS = {
    "battle": ["战斗", "出击", "敌人", "进攻", "防守", "战场", "武器", "源石技艺"],
    "intimate": ["休息", "夜晚", "安静", "星空", "月光", "独处", "私密"],
    "farewell": ["告别", "再见", "离开", "永别", "最后一面", "送别"],
    "confrontation": ["对峙", "质问", "背叛", "敌人", "对立", "冲突"],
    "comfort": ["安慰", "别怕", "没事", "我在", "陪伴", "守护"],
    "reflection": ["回忆", "过去", "曾经", "记忆", "往事", "思考"],
}


def classify_situation_v2(
    title: str,
    text: str,
    interlocutor: str | None = None,
) -> str:
    """多信号场景分类

    信号源：
    1. 语音标题关键词（现有 VOICE_SITUATION_MAP）
    2. 对话内容情感（新增）
    3. 对话对象（新增）

    使用多数投票融合多信号。

    Args:
        title: 语音标题
        text: 对话文本
        interlocutor: 对话对象

    Returns:
        场景类型字符串
    """
    signals: dict[str, str] = {}

    # 信号 1：标题匹配（现有逻辑）
    for key, sit_type in VOICE_SITUATION_MAP:
        if key in title:
            signals["title"] = sit_type
            break

    # 信号 2：内容关键词
    content_scores: dict[str, int] = {}
    for sit_type, keywords in _CONTENT_SITUATION_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in text)
        if score > 0:
            content_scores[sit_type] = score

    if content_scores:
        best_content_sit = max(content_scores, key=cast(Callable[[str], int], content_scores.get))
        signals["content"] = best_content_sit

    # 信号 3：对话对象
    if interlocutor:
        if interlocutor in ["博士", "Doctor"]:
            signals["interlocutor"] = "trust"  # 对博士通常是信任场景
        elif interlocutor in ["敌人", "整合运动"]:
            signals["interlocutor"] = "confrontation"

    # 融合：多数投票
    if signals:
        from collections import Counter

        vote_counts = Counter(signals.values())
        # 标题信号权重更高
        if "title" in signals:
            return signals["title"]
        return vote_counts.most_common(1)[0][0]

    return "casual"


# ──────────────────────────────────────────────
# 对话对象内容推断（升级新增）
# ──────────────────────────────────────────────


def infer_interlocutor_from_content(
    text: str,
    known_characters: list[str] | None = None,
) -> str | None:
    """从对话内容推断说话对象

    线索：
    - 直接称呼："博士，你来了" → 对象是博士
    - 第二人称 + 已知角色名

    Args:
        text: 对话文本
        known_characters: 已知角色名列表

    Returns:
        推断的对话对象，或 None
    """
    if known_characters is None:
        known_characters = ["博士", "Doctor", "凯尔希", "阿米娅", "W", "特雷西斯"]

    for char in known_characters:
        if char in text and len(char) >= 2:
            # 只认明确的称呼/身份句，避免把「你啊，阿米娅身上的那个」
            # 「你和凯尔希在这里」这类只是提到名字的句子误判为对话对象
            patterns = [
                rf"^{char}[，,]",  # 句首称呼："博士，你来了"
                rf"[，,]\s*{char}[。！？!?]",  # 句末称呼："我等你很久了，博士。"
                rf"(?:你|您)(?:是|就是|便是|想必是|一定是)\s*{char}",  # "你就是博士"
            ]
            if any(re.search(p, text) for p in patterns):
                return char

    return None


# ──────────────────────────────────────────────
# 交互式复核（--interactive）
# ──────────────────────────────────────────────


def _review_low_confidence_lines(
    annotated_lines: list[dict[str, Any]],
    input_fn: Callable[[str], str] = input,
) -> int:
    """逐条复核时期推断，返回用户修改的行数。

    覆盖范围（排除档案）：
      - ``phase_confidence`` 为 low / unknown 的行；
      - ``phase_scope == "corpus"`` 的行 —— 即「按角色整体归属给的时期」，
        这类行虽然标了 medium，但没有台词级证据，正是最该人工确认的一类。

    直接回车保留推断结果；输入 ``q`` 结束复核；输入时期 id 或中文名
    （``babel`` / ``巴别塔``）则覆盖该行并标记为用户确认。非交互环境
    （EOF）自动结束。
    """

    def _confidence_of(line: dict[str, Any]) -> str:
        ctx = line.get("context", {})
        return str(ctx.get("phase_confidence") or line.get("_inference_confidence") or "unknown")

    def _scope_of(line: dict[str, Any]) -> str:
        ctx = line.get("context", {})
        return str(ctx.get("phase_scope") or line.get("_inference_scope") or "line")

    pending = [
        line
        for line in annotated_lines
        if line.get("source") != "archive"
        and (_confidence_of(line) in ("low", "unknown") or _scope_of(line) == "corpus")
    ]
    if pending:
        print(
            f"[interactive] 待复核 {len(pending)} 行（置信度 low/unknown 或语料级归属，可选 {'/'.join(PHASE_ORDER)}）",
            file=sys.stderr,
        )

    changed = 0
    total = len(pending)
    for idx, line in enumerate(pending, start=1):
        ctx = line.get("context", {})
        prompt = (
            f"[{idx}/{total}] [{line.get('id', '?')}] {line.get('source')} | "
            f"{line.get('source_detail') or ''} | {str(line.get('text', ''))[:40]}\n"
            f"  当前时期={ctx.get('phase', 'unknown')}（{_confidence_of(line)}/{_scope_of(line)}，"
            f"{str(ctx.get('phase_source', ''))[:40]}）。"
            "输入新时期（回车保留 / q 结束）: "
        )
        try:
            answer = input_fn(prompt).strip()
        except EOFError:
            break
        if answer.lower() == "q":
            break
        if not answer:
            continue
        phase_id = PHASE_LABEL_MAP.get(answer, answer)
        if phase_id not in PHASE_ORDER:
            print(f"  跳过：未知时期 {answer!r}（可选 {'/'.join(PHASE_ORDER)}）", file=sys.stderr)
            continue
        ctx["phase"] = phase_id
        ctx["phase_source"] = "用户复核确认"
        ctx["phase_confidence"] = "high"
        ctx["phase_scope"] = "line"
        line["_inference_source"] = "用户复核确认"
        line["_inference_confidence"] = "high"
        line["_inference_scope"] = "line"
        changed += 1
    return changed


# ──────────────────────────────────────────────
# 构建语境化数据
# ──────────────────────────────────────────────


@_lru_cache(maxsize=128)
def _infer_phase_cached(operator_name: str) -> str:
    """通过 phase_inferrer 推断干员默认时期（带 LRU 缓存）

    仅缓存 operator_name → phase 字符串，避免存储完整 PhaseInferenceResult。
    缓存上限 128 条，超出时淘汰最久未使用的条目。
    """
    if not HAS_PHASE_INFERRER:
        return "unknown"
    result = infer_default_phase_for_operator(operator_name)
    if result.phase != "unknown":
        OPERATOR_DEFAULT_PHASE[operator_name] = result.phase
        logger.info(
            "自动推断: %s → %s (来源: %s, 置信度: %s)", operator_name, result.phase, result.source, result.confidence
        )
    phase: str = result.phase
    return phase


def _get_default_phase(operator_name: str, operator_data: dict[str, Any] | None = None) -> str:
    """获取干员的默认时期

    推断优先级：
    1. OPERATOR_DEFAULT_PHASE 缓存（快速路径，离线可用）
    2. operator_data 的所属势力（本地映射，离线可用，不联网）
    3. phase_inferrer 自动推断（PRTS 分类标签 + 内容聚类，带 lru_cache）

    Args:
        operator_name: 干员中文名
        operator_data: game_data_parser 输出；提供时先用阵营做本地推断，
            避免离线环境下退化成 unknown（或为了查分类而发网络请求）
    """
    # 快速路径：已有缓存
    if operator_name in OPERATOR_DEFAULT_PHASE:
        cached_phase: str = OPERATOR_DEFAULT_PHASE[operator_name]
        return cached_phase

    # 本地阵营推断：不依赖网络，优先级高于联网查分类标签
    if operator_data and HAS_PHASE_INFERRER:
        faction = str(operator_data.get("faction", "") or operator_data.get("所属势力", ""))
        faction_result = infer_phase_from_faction(faction)
        if faction_result:
            inferred_phase = str(faction_result.phase)
            OPERATOR_DEFAULT_PHASE[operator_name] = inferred_phase
            logger.info(
                "本地推断: %s → %s (来源: %s, 置信度: %s)",
                operator_name,
                inferred_phase,
                faction_result.source,
                faction_result.confidence,
            )
            return inferred_phase

    # 自动推断（带 lru_cache，上限 128 条）
    return _infer_phase_cached(operator_name)


def build_context_json(
    operator_data: dict[str, Any],
    story_data_list: list[list[dict[str, Any]]],
    timeline: list[dict[str, Any]],
    interactive: bool = False,
) -> dict[str, Any]:
    """构建完整的 context.json"""
    annotated_lines = []
    inference_results = []  # 推断记录，用于生成报告

    # 确定语音行的默认时期（自动推断）
    operator_name = operator_data.get("name_zh") or operator_data.get("name", "")
    default_phase = _get_default_phase(operator_name, operator_data)

    # 角色级时期档案：档案时间线 + 现时锚点，用于语音行的语料归属
    phase_profile = None
    if HAS_PHASE_INFERRER:
        phase_profile = infer_phase_profile(operator_data, default_phase=default_phase)
        if phase_profile.primary_phase != "unknown":
            logger.info(
                "时期档案: %s → %s（%s，履历 %s）",
                operator_name,
                phase_profile.primary_phase,
                phase_profile.confidence,
                "→".join(phase_profile.candidates) or "-",
            )

    # 收集所有语音行文本，用于内容聚类 fallback
    voice_texts = [vl.get("text", "") for vl in operator_data.get("voice_lines", [])]

    # 1. 标注语音
    for i, vl in enumerate(operator_data.get("voice_lines", [])):
        result = annotate_voice_line(vl, i, default_phase, voice_texts, phase_profile)
        annotated_lines.append(result)
        inference_results.append(
            {
                "id": result["id"],
                "phase": result["context"]["phase"],
                "source": result.get("_inference_source", "default"),
                "confidence": result.get("_inference_confidence", "unknown"),
            }
        )

    # 2. 标注剧情对话
    story_idx = 0
    for story_data in story_data_list:
        for line in story_data:
            if line.get("is_target"):
                result = annotate_story_line(line, story_idx, default_phase, phase_profile)
                annotated_lines.append(result)
                inference_results.append(
                    {
                        "id": result["id"],
                        "phase": result["context"]["phase"],
                        "source": result.get("_inference_source", "default"),
                        "confidence": result.get("_inference_confidence", "unknown"),
                    }
                )
                story_idx += 1

    # 3. 标注档案段落
    for i, archive in enumerate(operator_data.get("archives", [])):
        text = archive.get("text", "") if isinstance(archive, dict) else str(archive)
        if text:
            annotated_lines.append(annotate_archive_text(text, i))

    # 2b. 交互式复核（仅 --interactive 传入时由 CLI 调用；此处不读取 stdin）
    if interactive:
        _review_low_confidence_lines(annotated_lines)
        # 复核后重建推断记录：否则 inference_report 仍按复核前的低置信结果汇总，
        # 出现「报告说 38 条 low、实际已改 1 条」的自相矛盾
        inference_results = [
            {
                "id": line["id"],
                "phase": line["context"]["phase"],
                "source": line["context"].get("phase_source", "default"),
                "confidence": line["context"].get("phase_confidence", "unknown"),
            }
            for line in annotated_lines
            if line["source"] != "archive"
        ]

    # 统计
    source_dist: dict[str, int] = {}
    phase_dist: dict[str, int] = {}
    phase_confidence_dist: dict[str, int] = {}
    phase_scope_dist: dict[str, int] = {}
    phase_source_dist: dict[str, int] = {}
    situation_dist: dict[str, int] = {}
    interlocutor_dist: dict[str, int] = {}
    for line in annotated_lines:
        src = line["source"]
        source_dist[src] = source_dist.get(src, 0) + 1

        phase = line["context"]["phase"]
        if line["source"] != "archive":  # 档案不参与时期统计
            phase_dist[phase] = phase_dist.get(phase, 0) + 1
            conf_key = line["context"].get("phase_confidence", "unknown")
            phase_confidence_dist[conf_key] = phase_confidence_dist.get(conf_key, 0) + 1
            scope_key = line["context"].get("phase_scope", "line")
            phase_scope_dist[scope_key] = phase_scope_dist.get(scope_key, 0) + 1
            source_key = line["context"].get("phase_source", "unknown")
            source_key = source_key.split(":")[0].split("[")[0].strip() or "unknown"
            phase_source_dist[source_key] = phase_source_dist.get(source_key, 0) + 1

        sit = line["context"]["situation_type"]
        situation_dist[sit] = situation_dist.get(sit, 0) + 1

        # 对话对象分布（P1-4 生产者侧：data_injector 的 --section context 需要）
        interlocutor = line["context"].get("interlocutor") or "unknown"
        interlocutor_dist[interlocutor] = interlocutor_dist.get(interlocutor, 0) + 1

    # 时期按 PHASE_ORDER 排序输出，便于人工对照时间轴
    ordered_phase_dist = {p: phase_dist[p] for p in PHASE_ORDER if p in phase_dist}
    ordered_phase_dist.update({p: c for p, c in phase_dist.items() if p not in ordered_phase_dist})
    phase_low_confidence = sum(c for k, c in phase_confidence_dist.items() if k in ("low", "unknown"))
    phase_total = sum(phase_dist.values()) or 1

    # 生成推断报告
    inference_report = generate_inference_report(inference_results) if HAS_PHASE_INFERRER else None

    return {
        "character": operator_data.get("name_zh") or operator_data.get("name", ""),
        "slug": operator_data.get("slug", ""),
        "source_url": operator_data.get("source_url", ""),
        "page_type": operator_data.get("page_type", ""),
        "timeline": timeline,
        "phase_profile": phase_profile.to_dict() if phase_profile is not None else None,
        "annotated_lines": annotated_lines,
        "annotated_relations": [],  # 由升级后的 relationship_graph 填充
        "inference_report": inference_report,
        # 过渡期双写：顶层与 stats 各存一份，等待下游全部改用 stats 后再移除顶层键
        "situation_distribution": situation_dist,
        "interlocutor_distribution": interlocutor_dist,
        "stats": {
            "total_lines": len(annotated_lines),
            "source_distribution": source_dist,
            "phase_distribution": ordered_phase_dist,
            "phase_confidence_distribution": phase_confidence_dist,
            "phase_scope_distribution": phase_scope_dist,
            "phase_source_distribution": phase_source_dist,
            "phase_low_confidence_ratio": round(phase_low_confidence / phase_total, 3),
            "situation_distribution": situation_dist,
            "interlocutor_distribution": interlocutor_dist,
        },
    }


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(description="语境标注器")
    parser.add_argument("--operator-json", required=True, help="game_data_parser 的输出 JSON 路径")
    parser.add_argument(
        "--story-json", action="append", default=[], help="story_extractor 的输出 JSON 路径（可多次指定）"
    )
    parser.add_argument(
        "--knowledge-md", default=None, help="knowledge.md 路径（可选，用于提取时间线；缺失时不填时间线）"
    )
    parser.add_argument("--output", required=True, help="输出 context.json 路径")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="逐条复核阶段推断置信度为 low/unknown 的行（语音与剧情都包含；"
        "回车保留 / 输入时期 id 或中文名覆盖 / q 结束）",
    )
    args = parser.parse_args()

    operator_data = load_operator_data(args.operator_json)
    story_data_list = [load_story_data(p) for p in args.story_json]
    timeline = load_timeline(args.knowledge_md)

    context = build_context_json(operator_data, story_data_list, timeline, interactive=args.interactive)

    # 清理内部字段（不输出到最终 JSON）
    # 三者必须一起 pop：_inference_scope 曾被漏掉，导致它随 context.json 落盘
    # （随包两个档案共 84 行泄漏），既污染 schema 又让下游误当成正式字段。
    for line in context["annotated_lines"]:
        line.pop("_inference_source", None)
        line.pop("_inference_confidence", None)
        line.pop("_inference_scope", None)

    # 添加 schema 版本号
    context["schema_version"] = "1.1.0"

    # 写入前进行 schema 校验
    validation_errors = validate_context(context)
    if validation_errors:
        for err in validation_errors:
            print(f"schema 验证错误: {err}", file=sys.stderr)
        print(f"警告：context.json 存在 {len(validation_errors)} 项 schema 验证错误", file=sys.stderr)

    atomic_write_json(args.output, context)

    output_summary = {
        "success": True,
        "total_lines": context["stats"]["total_lines"],
        "source_distribution": context["stats"]["source_distribution"],
        "phase_distribution": context["stats"]["phase_distribution"],
        "timeline_phases": len(context["timeline"]),
        "output": args.output,
    }

    # 添加推断报告摘要
    if context.get("inference_report"):
        report = context["inference_report"]
        output_summary["inference_report"] = {
            "unknown_pct": report["unknown_pct"],
            "confidence_distribution": report["confidence_distribution"],
        }
        if report["suggestions"]:
            output_summary["inference_suggestions"] = report["suggestions"]

    print(json.dumps(output_summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
