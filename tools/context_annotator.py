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
from typing import Any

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
    PHASE_SORT_INDEX,
    TIMELINE_RE,
    VOICE_INTERLOCUTOR_MAP,
    VOICE_SITUATION_MAP,
)
from shared_utils import (
    InputFileError,
    atomic_write_json,
    load_json_required,
    read_text_utf8,
    setup_logging,
    validate_context,
    validate_path,
)

logger = setup_logging("context_annotator")

_VALID_PHASES = frozenset(PHASE_ORDER)
_VALID_CONFIDENCE = frozenset({"high", "medium", "low", "unknown"})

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


def _load_json_checked(path: str) -> dict[str, Any]:
    """加载必需输入 JSON（带路径安全校验与退出码 2 的前置错误报告）"""
    try:
        safe_path = _validate_path(path)
    except ValueError as exc:
        import cli

        cli.fail_usage(str(exc))
    try:
        data: dict[str, Any] = load_json_required(safe_path)
        return data
    except InputFileError as exc:
        import cli

        cli.fail_usage(str(exc))
    raise AssertionError("unreachable")  # pragma: no cover


def load_operator_data(path: str) -> dict[str, Any]:
    """加载 game_data_parser 的输出（顶层必须为 JSON 对象）"""
    return _load_json_checked(path)


def load_story_data(path: str) -> list[dict[str, Any]]:
    """加载 story_extractor 的输出（支持 ``{"dialogues": [...]}`` 或裸数组）。

    损坏/类型不符属于输入前置错误，由 :func:`_load_json_checked` 统一以退出码 2 结束。
    """
    data = _load_json_checked(path)
    dialogues = data.get("dialogues", [])
    if dialogues is None:
        return []
    if not isinstance(dialogues, list):
        import cli

        cli.fail_usage(f"--story-json 的 dialogues 字段应为数组：{path}")
    result: list[dict[str, Any]] = []
    for item in dialogues:
        if isinstance(item, dict):
            result.append(item)
    return result


def _resolve_phase_label(label: str) -> str | None:
    """把 knowledge.md 的中文时期标签解析为规范时期 id（优先最长匹配）"""
    label = label.strip()
    if label in PHASE_LABEL_MAP:
        mapped: str = PHASE_LABEL_MAP[label]
        return mapped
    # 处理「巴别塔时期（内战）」这类带括号/补充说明的标签：取最长命中的已知键
    for key in sorted(PHASE_LABEL_MAP, key=len, reverse=True):
        if key in label:
            found: str = PHASE_LABEL_MAP[key]
            return found
    if label in _VALID_PHASES:
        return label
    return None


def load_timeline(knowledge_path: str | None) -> list[dict[str, Any]]:
    """从 knowledge.md 中提取时间线定义

    使用 PHASE_LABEL_MAP 将中文时期标签（如"早期"、"巴别塔时期"）映射为
    规范化英文 id（如 "early"、"babel"），确保 timeline[].id 与
    annotated_lines[].context.phase 值一致。

    修复点：
    - 同一时期多个年份段合并为一条，不再产生重复 id；
    - 忽略括号说明导致无法对齐 phase 的乱码 id（未识别的自定义标签跳过并告警）；
    - start > end 自动纠正，结果按年份起点升序排列。

    ``knowledge_path`` 为空、文件不存在或没有标准时间线格式时返回空列表。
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

    merged: dict[str, dict[str, Any]] = {}
    for match in TIMELINE_RE.finditer(text):
        raw_label = match.group(3).strip()
        phase_id = _resolve_phase_label(raw_label)
        if not phase_id or phase_id == "unknown":
            logger.warning("时间线标签 %r 未映射到已知时期 id，已跳过该条", raw_label)
            continue
        start, end = int(match.group(1)), int(match.group(2))
        if start > end:
            start, end = end, start
        if phase_id in merged:
            item = merged[phase_id]
            old_start, old_end = (int(x) for x in str(item["range"]).split("-", 1))
            item["range"] = f"{min(start, old_start)}-{max(end, old_end)}"
            if raw_label not in str(item["label"]):
                item["label"] = f"{item['label']} / {raw_label}"
        else:
            merged[phase_id] = {
                "id": phase_id,
                "label": raw_label,
                "range": f"{start}-{end}",
                "summary": "",
            }

    def _sort_key(item: dict[str, Any]) -> tuple[int, int]:
        pid = str(item["id"])
        start_s = str(item["range"]).split("-", 1)[0]
        return (PHASE_SORT_INDEX.get(pid, len(PHASE_ORDER)), int(start_s) if start_s.isdigit() else 0)

    return sorted(merged.values(), key=_sort_key)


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
    if default_phase and default_phase in _VALID_PHASES:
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
    raw_title = line.get("label") or line.get("title") or ""
    title = raw_title if isinstance(raw_title, str) else str(raw_title)
    raw_text = line.get("text")
    text = raw_text if isinstance(raw_text, str) else ("" if raw_text is None else str(raw_text))

    # 推断对话对象：标题映射优先（长键优先防前缀抢占），标题已显式映射为 None 时不回退内容
    interlocutor = None
    title_matched = False
    for key in sorted(VOICE_INTERLOCUTOR_MAP, key=len, reverse=True):
        if key in title:
            interlocutor = VOICE_INTERLOCUTOR_MAP[key]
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


def _normalize_narration(value: Any) -> list[str]:
    """把旁白字段规范化为字符串数组（兼容历史 story.json 里误存的字符串化 JSON 数组）"""
    if isinstance(value, list):
        return [str(v).strip() for v in value if v is not None and str(v).strip()]
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if v is not None and str(v).strip()]
        return [s]
    return []


def annotate_story_line(
    line: dict[str, Any], index: int, default_phase: str = "unknown", profile: Any = None
) -> dict[str, Any]:
    """标注单条剧情对话行

    剧情行自带合法 ``phase``（story_extractor 依据章节/场景推断）时以元数据为准
    （默认 high 置信度；若上游显式携带合法 phase_confidence 则透传）；
    非法或 unknown 时期回退到统一多证据融合。
    """
    raw_meta_phase = line.get("phase", "unknown")
    metadata_phase = str(raw_meta_phase) if isinstance(raw_meta_phase, str) else "unknown"
    text = line.get("text", "") if isinstance(line.get("text", ""), str) else str(line.get("text", "") or "")
    interlocutor = line.get("reply_to") if isinstance(line.get("reply_to"), str) else None

    if metadata_phase in _VALID_PHASES:
        phase = metadata_phase
        phase_source = str(line.get("phase_source") or "剧情元数据(story_extractor)")
        conf = line.get("phase_confidence")
        phase_confidence = str(conf) if isinstance(conf, str) and conf in _VALID_CONFIDENCE else "high"
        phase_scope = "line"
    else:
        phase, phase_source, phase_confidence, phase_scope = _infer_line_phase(text, default_phase, None, profile)

    raw_sit = line.get("situation_type")
    situation = (
        raw_sit
        if isinstance(raw_sit, str) and raw_sit
        else classify_situation_v2(str(line.get("scene", "") or ""), text, interlocutor)
    )
    scene = str(line.get("scene", "") or "")

    result = {
        "id": f"S{index:03d}",
        "text": text,
        "source": "story",
        "source_detail": scene,
        "context": {
            "phase": phase,
            "phase_source": phase_source,
            "phase_confidence": phase_confidence,
            "phase_scope": phase_scope,
            "scene": scene,
            "interlocutor": interlocutor,
            "preceding_event": "",
            "situation_type": situation,
        },
        "narration": _normalize_narration(line.get("narration")),
        "speech_acts": [],
        "emotion": {},
    }
    result["_inference_source"] = phase_source
    result["_inference_confidence"] = phase_confidence
    result["_inference_scope"] = phase_scope
    return result


def annotate_archive_text(archive_text: str, index: int) -> dict[str, Any]:
    """标注档案段落（作为背景知识，不参与时期/情境/对话对象分布统计）"""
    return {
        "id": f"A{index:03d}",
        "text": archive_text,
        "source": "archive",
        "source_detail": f"档案#{index + 1}",
        "context": {
            "phase": "unknown",
            "phase_source": "档案背景",
            "phase_confidence": "unknown",
            "phase_scope": "prior",
            "scene": "档案",
            "interlocutor": None,
            "preceding_event": "",
            "situation_type": "casual",
        },
        "narration": [],
        "speech_acts": [],
        "emotion": {},
    }


# ──────────────────────────────────────────────
# 场景分类增强（升级新增）
# ──────────────────────────────────────────────

# 内容级场景关键词（统一使用 SITUATION_KEYWORDS 规范标签体系 + casual，消除
# battle/confrontation/confront 三套同义桶分裂的情况）
_CONTENT_SITUATION_KEYWORDS: dict[str, list[str]] = {
    "confront": ["战斗", "敌人", "对峙", "质问", "背叛", "对立", "冲突", "交战", "防线"],
    "command": ["出击", "进攻", "防守", "命令", "执行", "集合", "全员", "立刻出发"],
    "comfort": ["安慰", "别怕", "没事", "我在", "陪伴", "守护", "没关系"],
    "casual": ["休息", "夜晚", "安静", "星空", "月光", "独处", "日常", "闲聊", "轻松"],
    "reminisce": ["回忆", "过去", "曾经", "记忆", "往事", "以前"],
    "decide": ["决定", "必须", "抉择", "选择", "只能如此", "别无选择"],
}

_SITUATION_PRIORITY = ("confront", "command", "comfort", "reminisce", "decide", "casual")


def classify_situation_v2(
    title: str,
    text: str,
    interlocutor: str | None = None,
) -> str:
    """多信号场景分类（加权投票，统一使用 SITUATION_KEYWORDS 六类标签 + casual）

    信号与权重：
    - 语音标题（VOICE_SITUATION_MAP）：权重 2
    - 内容关键词（命中关键词最多的标签）：权重 2
    - 对话对象（博士→casual，敌人/整合运动→confront）：权重 1

    各标签累加权重后取最高分；平票按（标题/内容信号中最早出现的标签）→固定标签顺序裁决，
    不再出现「标题命中就无视内容直接返回」的一票否决，且不会把 title 之外的票数漏算。

    Args:
        title: 语音标题
        text: 对话文本
        interlocutor: 对话对象

    Returns:
        场景类型字符串（confront / command / comfort / reminisce / decide / casual）
    """
    from collections import Counter

    title = str(title or "")
    text = str(text or "")
    votes: dict[str, int] = Counter()
    # 记录每个标签出现的优先级序号（用于平票时确定性裁决）
    rank_order: dict[str, int] = {}
    next_rank = 0

    def _record(sig_label: str, weight: int) -> None:
        nonlocal next_rank
        votes[sig_label] += weight
        if sig_label not in rank_order:
            rank_order[sig_label] = next_rank
            next_rank += 1

    for key, sit_type in VOICE_SITUATION_MAP:
        if key in title:
            _record(sit_type, 2)
            break

    content_scores: dict[str, int] = {}
    for sit_type, keywords in _CONTENT_SITUATION_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in text)
        if score > 0:
            content_scores[sit_type] = score

    if content_scores:
        best_content_sit = min(
            content_scores,
            key=lambda s: (-content_scores[s], _SITUATION_PRIORITY.index(s) if s in _SITUATION_PRIORITY else 99),
        )
        _record(best_content_sit, 2)

    if interlocutor:
        if interlocutor in ("博士", "Doctor"):
            _record("casual", 1)
        elif interlocutor in ("敌人", "整合运动"):
            _record("confront", 1)

    if not votes:
        return "casual"

    return min(votes, key=lambda s: (-votes[s], rank_order.get(s, 99)))


# ──────────────────────────────────────────────
# 对话对象内容推断（升级新增）
# ──────────────────────────────────────────────


def infer_interlocutor_from_content(
    text: str,
    known_characters: list[str] | None = None,
) -> str | None:
    """从对话内容推断说话对象（只认明确称呼/身份句，忽略顺带提及）

    线索：
    - 句首称呼："博士，你来了" / "博士！你看" → 博士
    - 句末称呼："我等你很久了，博士。" / "你好，博士" → 博士
    - 身份确认："你就是博士"

    修复点：
    - 单字符英文名（如 ``W``）也可识别（加 ASCII 词边界防止误切英文单词）；
    - ``re.escape`` 转义角色名，含括号/正则元字符的名字不再抛 re.error；
    - 支持感叹号称呼（``博士！``）与无句末标点称呼（``你好，博士``）；
    - 长名字优先匹配。
    """
    if not isinstance(text, str) or not text:
        return None
    if known_characters is None:
        known_characters = ["博士", "Doctor", "凯尔希", "阿米娅", "W", "特雷西斯"]

    ordered_chars = sorted((c for c in known_characters if isinstance(c, str) and c), key=len, reverse=True)
    for char in ordered_chars:
        esc = re.escape(char)
        if char.isascii() and len(char) == 1:
            esc = rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])"
        patterns = [
            rf"(?:^|[\n])\s*{esc}(?=[，,：:！!。?？])",  # 句首称呼："博士，..." / "博士！..."
            rf"[，,]\s*{esc}(?=$|[\s。！？!?，,～~])",  # 逗号后称呼："我等你很久了，博士。"
            rf"(?:你|您)(?:是|就是|便是|想必是|一定是)\s*{esc}",  # "你就是博士"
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
        raw_ctx = line.get("context")
        ctx = raw_ctx if isinstance(raw_ctx, dict) else {}
        return str(ctx.get("phase_confidence") or line.get("_inference_confidence") or "unknown")

    def _scope_of(line: dict[str, Any]) -> str:
        raw_ctx = line.get("context")
        ctx = raw_ctx if isinstance(raw_ctx, dict) else {}
        return str(ctx.get("phase_scope") or line.get("_inference_scope") or "line")

    if not isinstance(annotated_lines, list):
        return 0
    pending = [
        line
        for line in annotated_lines
        if isinstance(line, dict)
        and line.get("source") != "archive"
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
        raw_ctx = line.get("context")
        if not isinstance(raw_ctx, dict):
            raw_ctx = {}
            line["context"] = raw_ctx
        ctx = raw_ctx
        prompt = (
            f"[{idx}/{total}] [{line.get('id', '?')}] {line.get('source')} | "
            f"{line.get('source_detail') or ''} | {str(line.get('text', ''))[:40]}\n"
            f"  当前时期={ctx.get('phase', 'unknown')}（{_confidence_of(line)}/{_scope_of(line)}，"
            f"{str(ctx.get('phase_source', ''))[:40]}）。"
            "输入新时期（回车保留 / q 结束）: "
        )
        try:
            answer = str(input_fn(prompt) or "").strip()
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


def _query_default_phase(operator_name: str) -> str:
    """通过 phase_inferrer 查询干员默认时期（不写全局常量表，也不做负缓存）"""
    if not operator_name or not HAS_PHASE_INFERRER:
        return "unknown"
    result = infer_default_phase_for_operator(operator_name)
    phase: str = str(result.phase)
    if phase != "unknown":
        logger.info("自动推断: %s → %s (来源: %s, 置信度: %s)", operator_name, phase, result.source, result.confidence)
    return phase


def _infer_phase_cached(operator_name: str) -> str:
    """委托给 :func:`_query_default_phase`（保留历史函数名供外部 monkeypatch）。

    注意：不再用 lru_cache 缓存 ``"unknown"``，也不改写 ``OPERATOR_DEFAULT_PHASE``，
    避免一次网络瞬断的 unknown 或推断结果污染后续所有角色调用。
    """
    return _query_default_phase(operator_name)


def _get_default_phase(operator_name: str, operator_data: dict[str, Any] | None = None) -> str:
    """获取干员的默认时期

    推断优先级：
    1. OPERATOR_DEFAULT_PHASE 内置预设表（只读，不修改模块常量）
    2. operator_data 的所属势力（本地映射，离线可用，不联网）
    3. phase_inferrer 自动推断（PRTS 分类标签；失败的 unknown 不缓存，避免瞬断后永久毒化）

    Args:
        operator_name: 干员中文名
        operator_data: game_data_parser 输出；提供时先用阵营做本地推断，
            避免离线环境下退化成 unknown（或为了查分类而发网络请求）
    """
    operator_name = (operator_name or "").strip()
    if not operator_name:
        return "unknown"

    if operator_name in OPERATOR_DEFAULT_PHASE:
        cached: str = OPERATOR_DEFAULT_PHASE[operator_name]
        return cached

    # 本地阵营推断：不依赖网络，优先级高于联网查分类标签
    if operator_data and HAS_PHASE_INFERRER:
        faction = str(operator_data.get("faction", "") or operator_data.get("所属势力", ""))
        faction_result = infer_phase_from_faction(faction)
        if faction_result and faction_result.phase != "unknown":
            inferred_phase = str(faction_result.phase)
            logger.info(
                "本地推断: %s → %s (来源: %s, 置信度: %s)",
                operator_name,
                inferred_phase,
                faction_result.source,
                faction_result.confidence,
            )
            return inferred_phase

    return _infer_phase_cached(operator_name)


def build_context_json(
    operator_data: dict[str, Any],
    story_data_list: list[list[dict[str, Any]]],
    timeline: list[dict[str, Any]],
    interactive: bool = False,
) -> dict[str, Any]:
    """构建完整的 context.json

    统计口径说明：``total_lines`` 与 ``source_distribution`` 统计全部行（含档案），
    而 ``phase_*``、``situation_distribution``、``interlocutor_distribution``
    均只统计实际对话行（voice + story），避免档案稀释分布比例。
    """
    from game_data_parser import to_slug

    annotated_lines = []
    inference_results = []  # 推断记录，用于生成报告

    # 确定语音行的默认时期（自动推断）
    operator_name = operator_data.get("name_zh") or operator_data.get("name", "") or ""
    operator_name = str(operator_name).strip()
    raw_slug = operator_data.get("slug")
    slug = (
        str(raw_slug).strip()
        if isinstance(raw_slug, str) and raw_slug.strip()
        else (to_slug(operator_name) if operator_name else "")
    )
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

    raw_voice = operator_data.get("voice_lines") or []
    voice_list = [vl for vl in raw_voice if isinstance(vl, dict)] if isinstance(raw_voice, list) else []
    raw_archives = operator_data.get("archives") or []
    archive_list = list(raw_archives) if isinstance(raw_archives, list) else []

    # 收集所有语音行文本，用于内容聚类 fallback
    voice_texts = [str(vl.get("text", "") or "") for vl in voice_list]

    # 1. 标注语音
    for i, vl in enumerate(voice_list):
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
    safe_story_list = story_data_list if isinstance(story_data_list, list) else []
    for story_data in safe_story_list:
        if not isinstance(story_data, list):
            continue
        for line in story_data:
            if isinstance(line, dict) and line.get("is_target"):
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

    # 3. 标注档案段落（跳过 None / 空白等非文本项，避免把字符串 "None" 当作角色档案污染语料）
    for i, archive in enumerate(archive_list):
        if archive is None:
            continue
        if isinstance(archive, dict):
            raw_t = archive.get("text")
            text = raw_t if isinstance(raw_t, str) else ("" if raw_t is None else str(raw_t))
        else:
            text = str(archive)
        text = text.strip()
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

        if line["source"] != "archive":  # 情境与对话对象分布同样只统计对话行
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
        "character": operator_name,
        "slug": slug,
        "source_url": operator_data.get("source_url", "") or "",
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
    import cli

    cli.require_assets()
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

    # 若上游 game_data_parser 落盘的是带 error 的失败结果（非严格遗留文件），不能当成正常输入
    operator_data = load_operator_data(args.operator_json)
    if operator_data.get("error") and not (operator_data.get("voice_lines") or operator_data.get("archives")):
        cli.fail_usage(f"operator_data 记录了解析失败（{operator_data.get('error')}），请先成功执行 game_data_parser")

    operator_name = str(operator_data.get("name_zh") or operator_data.get("name") or "").strip()
    if not operator_name:
        cli.fail_usage("operator_data 缺少非空角色名（name_zh / name）")
    operator_data["name_zh"] = operator_name

    story_data_list = [load_story_data(p) for p in args.story_json]
    timeline = load_timeline(args.knowledge_md)

    context = build_context_json(operator_data, story_data_list, timeline, interactive=args.interactive)

    # 清理内部字段（不输出到最终 JSON）
    for line in context["annotated_lines"]:
        line.pop("_inference_source", None)
        line.pop("_inference_confidence", None)
        line.pop("_inference_scope", None)

    # 添加 schema 版本号
    context["schema_version"] = "1.1.0"

    # 空语料防线：0 行 annotated_lines 说明输入没有任何可用语音/剧情/档案，不能报假成功
    if not context["annotated_lines"]:
        cli.safe_print(
            "错误：未标注到任何有效语料行（voice / story / archive 均为空），已拒绝生成空壳 context.json",
            file=sys.stderr,
        )
        err_payload = {
            "success": False,
            "error": "没有可用的对话或档案语料",
            "output": args.output,
        }
        cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        cli.finish(err_payload)

    # 写入前进行 schema 校验：失败则不写盘（避免留下坏文件误导下游 --resume 或手工使用）
    validation_errors = validate_context(context)
    if validation_errors:
        for err in validation_errors:
            cli.safe_print(f"schema 验证错误: {err}", file=sys.stderr)
        err_payload = {
            "success": False,
            "error": f"context.json 未通过 schema 校验（{len(validation_errors)} 项错误）",
            "validation_errors": validation_errors,
        }
        cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        cli.finish(err_payload)

    try:
        safe_output = _validate_path(args.output)
    except ValueError as exc:
        cli.fail_usage(str(exc))
    atomic_write_json(safe_output, context)

    output_summary: dict[str, Any] = {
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

    cli.safe_print(json.dumps(output_summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
