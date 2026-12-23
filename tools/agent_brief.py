#!/usr/bin/env python3
"""证据简报编译器（agent_brief.py）— 为 AI 成文/修订打包「一次读完」的证据上下文。

背景：
    工具链产出大量量化 JSON（指纹、话语行为、关系、时序、校验报告），但它们分散在
    6+ 个文件中，且主要是统计指标（如「省略号频率 17.4%」）。AI Agent 若只盯着指标，
    写出的 Layer 2 示例台词往往像套公式。本模块把分散产物编译为一份高信号的
    ``agent_brief.md``：

    1. 写作硬契约（文件路径、机器可解析的标题与字段格式、禁止串味）；
    2. 角色基础资料卡（种族/阵营/职业/出身等客观元数据）；
    3. 本轮优先修订清单（上次 persona_validator / canon_checker 报告的薄弱层、
       违反示例、时期特异性冲突与改进建议——支撑「定向修订」而非重写盲改）；
    4. 量化约束数据（直接复用 data_injector 的格式化器）；
    5. 原声台词证据库（按对话对象、话语行为、场景类型分层抽样真实台词并附 ID，
       让 AI 模仿原声语感）；
    6. 时期时间线骨架与自检闭环命令。

CLI：
    python3 tools/agent_brief.py --slug w
    python3 tools/agent_brief.py --slug w --output-dir ./operators/w --stdout
"""

from __future__ import annotations

import argparse
import math
from collections import Counter
from pathlib import Path
from typing import Any

import assets
import cli
import data_injector
from constants import ACT_TYPE_LABELS, PHASE_LABEL_MAP
from shared_utils import atomic_write_text, load_json_safe, validate_slug

# 样本过滤边界：短于 6 字往往只有语气词/省略号，长于 150 字放进简报性价比低
_MIN_SAMPLE_LEN = 6
_MAX_SAMPLE_LEN = 150

_BASIC_FIELD_LABELS: tuple[tuple[str, str], ...] = (
    ("name_zh", "中文名"),
    ("name_en", "英文名/代号"),
    ("race", "种族"),
    ("faction", "阵营"),
    ("country", "所属国家/势力"),
    ("position", "阵营细分/归属"),
    ("profession", "职业"),
    ("branch", "职业分支"),
    ("rarity", "稀有度"),
    ("gender", "性别"),
    ("birthplace", "出身地"),
    ("birthday", "生日"),
    ("height", "身高"),
    ("combat_experience", "战斗经验"),
    ("infection_status", "矿石病感染状况"),
    ("tags", "定位标签"),
)

# 校验报告 global 中的层键 → 可读层名
_VALIDATION_LAYER_LABELS: tuple[tuple[str, str], ...] = (
    ("layer0_core_personality", "Layer 0 核心性格"),
    ("layer1_identity", "Layer 1 身份认知"),
    ("layer2_expression_style", "Layer 2 表达风格"),
    ("layer3_values", "Layer 3 决策与判断"),
    ("layer4_relations", "Layer 4 关系行为"),
    ("layer5_boundaries", "Layer 5 边界与禁忌"),
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _clean_text(value: Any, limit: int = 0) -> str:
    # 注意不能用 `value or ""`：数值 0 或 False 是合法值，不应被吞成空串
    raw = value if value is not None else ""
    text = " ".join(str(raw).split()).strip()
    if limit and len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _line_context(line: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(line.get("context"))


def _is_valid_sample(line: Any) -> bool:
    if not isinstance(line, dict):
        return False
    # 干员档案（archive）是第三人称客观设定说明，不能当作第一人称口吻样本
    if line.get("source") == "archive":
        return False
    text = line.get("text")
    if not isinstance(text, str):
        return False
    cleaned = _clean_text(text)
    return _MIN_SAMPLE_LEN <= len(cleaned) <= _MAX_SAMPLE_LEN


def _score_line(line: dict[str, Any]) -> float:
    ctx = _line_context(line)
    text = _clean_text(line.get("text"))
    score = 0.0
    if 12 <= len(text) <= 60:
        score += 3.0
    elif len(text) > 100:
        score -= 1.0
    confidence = str(ctx.get("phase_confidence") or "").lower()
    if confidence == "high":
        score += 2.0
    elif confidence == "medium":
        score += 1.0
    interlocutor = str(ctx.get("interlocutor") or "").strip()
    if interlocutor and interlocutor.lower() not in ("unknown", "未知"):
        score += 1.5
    source = str(line.get("source") or "")
    if source == "voice":
        score += 0.5
    elif source == "story":
        score += 0.3
    acts = [
        a
        for a in _as_list(line.get("speech_acts"))
        if isinstance(a, dict) and a.get("source") != "semantic" and str(a.get("type") or "").strip()
    ]
    if acts:
        score += 1.0
    return score


def _format_sample(line: dict[str, Any]) -> str:
    line_id = _clean_text(line.get("id")) or "?"
    ctx = _line_context(line)
    tags: list[str] = []
    phase = str(ctx.get("phase") or "").strip()
    if phase and phase.lower() != "unknown":
        tags.append(PHASE_LABEL_MAP.get(phase, phase))
    interlocutor = str(ctx.get("interlocutor") or "").strip()
    if interlocutor and interlocutor.lower() not in ("unknown", "未知"):
        tags.append(f"对{interlocutor}")
    detail = _clean_text(line.get("source_detail"))
    if detail:
        tags.append(detail[:20])
    tag_str = f"（{'｜'.join(tags[:3])}）" if tags else ""
    return f"- [{line_id}] {tag_str}{_clean_text(line.get('text'), 140)}"


def _top_keys(counter: Counter[str], limit: int) -> list[str]:
    # 次数相同时按键名字典序排列，保证跨进程输出完全可复现
    return [key for key, _ in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]


def select_voice_samples(lines: list[Any], max_per_group: int = 4) -> dict[str, list[tuple[str, list[dict[str, Any]]]]]:
    """从 ``annotated_lines`` 分层抽取代表性原声台词（纯函数、顺序确定性）。

    返回三个分桶，每个分桶为 ``(分组标题, 样本列表)`` 的有序列表：
      - ``by_interlocutor``：按对话对象分组（支撑 Layer 4 关系口吻）；
      - ``by_speech_act``：按高置信话语行为分组（排除 semantic 低置信标签）；
      - ``by_situation``：按非日常场景分组（战斗/严肃等情绪切换参照）。

    同一句台词在整份抽样中最多出现 2 次，避免通篇重复。
    """
    try:
        max_per_group = max(1, int(max_per_group))
    except (TypeError, ValueError):
        max_per_group = 4
    pool = [line for line in _as_list(lines) if _is_valid_sample(line)]
    # 以对象引用→原始序号映射做唯一键：既避免缺 id 行互相串号，又用整数序号做平局裁决，
    # 保证跨进程、跨运行结果顺序完全确定（不依赖内存地址大小排序）。
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for seq, line in enumerate(pool):
        scored.append((_score_line(line), seq, line))
    scored.sort(key=lambda item: (-item[0], item[1]))

    interlocutor_counter: Counter[str] = Counter()
    act_counter: Counter[str] = Counter()
    act_labels: dict[str, str] = {}
    situation_counter: Counter[str] = Counter()
    act_best_conf: dict[tuple[str, int], float] = {}

    for seq, line in enumerate(pool):
        ctx = _line_context(line)
        interlocutor = str(ctx.get("interlocutor") or "").strip()
        if interlocutor and interlocutor.lower() not in ("unknown", "未知"):
            interlocutor_counter[interlocutor] += 1
        situation = str(ctx.get("situation_type") or "").strip()
        if situation and situation.lower() != "unknown":
            situation_counter[situation] += 1
        for act in _as_list(line.get("speech_acts")):
            if not isinstance(act, dict) or act.get("source") == "semantic":
                continue
            act_type = str(act.get("type") or "").strip()
            if not act_type:
                continue
            act_counter[act_type] += 1
            label = _clean_text(act.get("label")) or ACT_TYPE_LABELS.get(act_type, act_type)
            act_labels.setdefault(act_type, label)
            try:
                conf = float(act.get("confidence", 0.0) or 0.0)
            except (TypeError, ValueError):
                conf = 0.0
            if not math.isfinite(conf):  # JSON 允许解析出 NaN/Infinity，需防 NaN 污染排序
                conf = 0.0
            key = (act_type, seq)
            if key not in act_best_conf or conf > act_best_conf[key]:
                act_best_conf[key] = conf

    used_seq: Counter[int] = Counter()

    def _pick(candidates: list[tuple[float, int, dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = []
        for _, seq, line in candidates:
            if used_seq[seq] >= 2:
                continue
            chosen.append(line)
            used_seq[seq] += 1
            if len(chosen) >= limit:
                break
        return chosen

    by_interlocutor: list[tuple[str, list[dict[str, Any]]]] = []
    for who in _top_keys(interlocutor_counter, 6):
        cands = [item for item in scored if str(_line_context(item[2]).get("interlocutor") or "").strip() == who]
        picked = _pick(cands, max_per_group)
        if picked:
            by_interlocutor.append((f"对「{who}」时（语料共 {interlocutor_counter[who]} 句）", picked))

    by_speech_act: list[tuple[str, list[dict[str, Any]]]] = []
    for act_type in _top_keys(act_counter, 6):
        # 同类型下优先取置信度更高、表达更典型的台词
        act_cands: list[tuple[float, int, dict[str, Any]]] = []
        for score, seq, line in scored:
            act_conf = act_best_conf.get((act_type, seq))
            if act_conf is not None:
                act_cands.append((score + min(max(act_conf, 0.0), 1.0) * 2.0, seq, line))
        act_cands.sort(key=lambda item: (-item[0], item[1]))
        picked = _pick(act_cands, max_per_group)
        if picked:
            label = ACT_TYPE_LABELS.get(act_type) or act_labels.get(act_type, act_type)
            by_speech_act.append((f"{label}（{act_type}）典型语气", picked))

    by_situation: list[tuple[str, list[dict[str, Any]]]] = []
    for situation in _top_keys(situation_counter, 5):
        cands = [
            item for item in scored if str(_line_context(item[2]).get("situation_type") or "").strip() == situation
        ]
        picked = _pick(cands, max_per_group)
        if picked:
            by_situation.append((f"场景类型 {situation}", picked))

    return {
        "by_interlocutor": by_interlocutor,
        "by_speech_act": by_speech_act,
        "by_situation": by_situation,
    }


def _format_basic_profile(od: dict[str, Any], meta: dict[str, Any]) -> list[str]:
    rows: list[str] = []
    for key, label in _BASIC_FIELD_LABELS:
        raw = od.get(key)
        value = "、".join(str(x).strip() for x in raw if str(x).strip()) if isinstance(raw, list) else _clean_text(raw)
        if value and value.lower() != "unknown":
            rows.append(f"- **{label}**：{value}")
    profile = _as_dict(meta.get("profile"))
    for key, label in (("identity", "身份定位"), ("faction", "阵营（档案）"), ("mbti", "MBTI（参考）")):
        value = _clean_text(profile.get(key))
        if value and value.lower() != "unknown" and not any(label in r for r in rows):
            rows.append(f"- **{label}**：{value}")
    impression = _clean_text(meta.get("impression"), 160)
    if impression:
        rows.append(f"- **一句话印象**：{impression}")
    return rows or ["- （暂未提取到结构化基础资料，请仅依据下方原声与资料撰写）"]


def _format_feedback(
    pv_report: dict[str, Any],
    canon_report: dict[str, Any],
) -> list[str]:
    lines: list[str] = []
    if pv_report and not pv_report.get("error"):
        score = pv_report.get("overall_score")
        grade = _clean_text(pv_report.get("grade"))
        lines.append(f"### Persona 一致性验证现状（总分 {score}，评级 {grade or '?'}）")
        global_sec = _as_dict(pv_report.get("global"))
        low_layers: list[str] = []
        violation_notes: list[str] = []
        for layer_key, label in _VALIDATION_LAYER_LABELS:
            sec = _as_dict(global_sec.get(layer_key))
            if not sec:
                continue
            try:
                layer_score = float(sec.get("score", 0) or 0)
            except (TypeError, ValueError):
                layer_score = 0.0
            if layer_score < 75.0:
                low_layers.append(f"{label} {layer_score:.1f} 分")
            violations = _as_list(sec.get("violations"))
            for v in violations[:2]:
                if not isinstance(v, dict):
                    continue
                rule = _clean_text(v.get("rule"), 80)
                examples = _as_list(v.get("examples"))
                ex_text = ""
                if examples and isinstance(examples[0], dict):
                    ex_text = _clean_text(examples[0].get("dialogue"), 70)
                if rule:
                    note = f"- {label}规则「{rule}」在语料中出现违反"
                    if ex_text:
                        note += f"，反例：「{ex_text}」"
                    violation_notes.append(note)
        if low_layers:
            lines.append("- **低于 75 分的薄弱层（优先补强或修正规则表述）**：" + "；".join(low_layers))
        if violation_notes:
            lines.append("- **规则与真实台词冲突样例**（判断是 Persona 规则写得绝对了，还是存在时期差异）：")
            lines.extend(violation_notes[:6])

        recs = _as_list(pv_report.get("recommendations"))
        rec_lines: list[str] = []
        for rec in recs:
            if not isinstance(rec, dict):
                continue
            suggestion = _clean_text(rec.get("suggestion"), 180)
            issue = _clean_text(rec.get("issue"), 120)
            target = _clean_text(rec.get("target"))
            if suggestion or issue:
                prefix = f"[{target}] " if target else ""
                rec_lines.append(
                    f"- {prefix}{suggestion or issue}" + (f"（问题：{issue}）" if suggestion and issue else "")
                )
        if rec_lines:
            lines.append("- **校验器改进建议**：")
            lines.extend(rec_lines[:8])

        inconsistencies = _as_list(pv_report.get("slice_inconsistencies"))
        inc_lines: list[str] = []
        for item in inconsistencies[:4]:
            if isinstance(item, dict) and item.get("description"):
                inc_lines.append(f"- {_clean_text(item.get('description'), 150)}")
        if inc_lines:
            lines.append("- **跨时期不一致信号（提示在规则中写明时期条件而非一刀切）**：")
            lines.extend(inc_lines)

    if canon_report and not canon_report.get("error"):
        summary = _as_dict(canon_report.get("summary"))
        try:
            conflicted = int(summary.get("conflicted", 0) or 0)
        except (TypeError, ValueError):
            conflicted = 0
        claims = _as_list(canon_report.get("claims"))
        conflict_lines: list[str] = []
        if conflicted:
            for c in claims:
                if isinstance(c, dict) and str(c.get("status") or "") == "conflicted":
                    text = _clean_text(c.get("claim") or c.get("statement") or c.get("text"), 120)
                    if text:
                        conflict_lines.append(f"- {text}")
                    if len(conflict_lines) >= 5:
                        break
            lines.append(f"### 设定交叉验证：存在 {conflicted} 处多来源冲突（canon_checker）")
            lines.extend(conflict_lines or ["- 请阅读 `validation.json` 核对冲突来源。"])

    if not lines:
        return ["当前尚无历史校验问题（首次成文或尚未运行 validate）：请严格依据下方量化约束与原声证据撰写。"]
    return lines


def _format_quantitative(output_dir: Path) -> str:
    chunks: list[str] = []
    specs: list[tuple[str, str, dict[str, Any] | None]] = []
    fp = load_json_safe(output_dir / "fingerprint.json")
    specs.append(("对话指纹与语言习惯", "fingerprint", fp if isinstance(fp, dict) else None))
    sa = load_json_safe(output_dir / "speech_act_profile.json")
    specs.append(("话语行为画像（9 种行为分布）", "speech_acts", sa if isinstance(sa, dict) else None))

    # 关系数据优先使用 relationship_graph.json（信息更全），回退 context.json（与 data_injector 一致）
    ctx_raw = load_json_safe(output_dir / "context.json")
    ctx = ctx_raw if isinstance(ctx_raw, dict) else {}
    rel_graph = load_json_safe(output_dir / "relationship_graph.json")
    rel_data: dict[str, Any] = ctx
    if isinstance(rel_graph, dict) and (
        _as_list(rel_graph.get("annotated_relations")) or _as_list(rel_graph.get("relations"))
    ):
        rel_data = rel_graph
    specs.append(("核心人际关系与强度", "relationships", rel_data if rel_data else None))

    ts = load_json_safe(output_dir / "temporal_slices.json")
    specs.append(("时序切片与性格偏移", "temporal", ts if isinstance(ts, dict) else None))

    for title, kind, data in specs:
        chunks.append(f"### {title}")
        if not data:
            chunks.append(f"（暂无 {kind} 数据文件，对应维度请结合下方原声证据审慎推断）\n")
            continue
        try:
            if kind == "fingerprint":
                rendered = data_injector.format_fingerprint(data)
            elif kind == "speech_acts":
                rendered = data_injector.format_speech_acts(data)
            elif kind == "relationships":
                rendered = data_injector.format_relationships(data)
            else:
                rendered = data_injector.format_temporal(data)
            chunks.append(rendered.strip() + "\n")
        except Exception as exc:  # 单个格式化器异常不应导致整份简报失败
            chunks.append(f"（{kind} 格式化跳过：{exc}）\n")
    return "\n".join(chunks).strip()


def _format_timeline(context: dict[str, Any]) -> list[str]:
    timeline = _as_list(context.get("timeline"))
    rows: list[str] = []
    for item in timeline:
        if not isinstance(item, dict):
            continue
        label = _clean_text(item.get("label") or item.get("id"))
        if not label:
            continue
        span = _clean_text(item.get("range"))
        summary = _clean_text(item.get("summary"), 100)
        row = f"- **{label}**" + (f"（{span}）" if span else "")
        if summary:
            row += f"：{summary}"
        rows.append(row)
    return rows


def _format_contract(name: str, missing: list[str]) -> list[str]:
    target_str = "、".join(f"`{f}`" for f in missing) if missing else "`knowledge.md`、`persona.md`（修订已存在版本）"
    return [
        f"1. **产出目标**：本次需要撰写或修订 {target_str}，保存在当前角色目录内（与 `meta.json` 同级）。",
        "2. **标题硬契约（`persona.md` 必须遵守，供 `persona_validator.py` 自动识别）**：",
        "   - 一级标题：`# " + name + " — Persona`",
        "   - 六个二级标题依次命名：`## Layer 0：核心性格`、`## Layer 1：身份`、`## Layer 2：表达风格`、"
        "`## Layer 3：决策与判断`、`## Layer 4：关系行为`、`## Layer 5：边界与雷区`，"
        "末尾放 `## Correction 记录`（无纠错时写「暂无」）。",
        "   - 各层规则优先写成 `- ` 开头的列表项（Layer 1 写身份要素，Layer 0 写可执行行为规则而非空泛形容词）。",
        "   - `Layer 2：表达风格` 正文开头必须包含三个独立字段行：`- 自称：...`、"
        "`- 口头禅：「...」、「...」`、`- 高频词：词1、词2、词3`，然后再展开 `### 说话方式` 与 `### 你会怎么说` 示例。",
        "3. **证据优先，禁止编造**：Layer 2 示例台词请模仿第 4 节原声证据库的句式、停顿与情绪色彩进行场景化创作，"
        "不要把「省略号频率 17.4%」这类统计词直接写进角色嘴里；关键经历、阵营与人物关系必须与客观资料及原声语境一致。",
        "4. **防串味红线**：不得代入模板、预设文档或样例中其他角色的专属经历、口癖、称谓习惯与组织履历；"
        "但本角色自身真实参与过的历史事件、所属组织与共同关系人物属于客观事实，必须如实保留，不得因防串味而回避。"
        "不确定的非核心细节宁可留白，也不要虚构重要剧情事实。",
        "5. **时期特异性**：若第 2 节指出某条性格规则只在特定时期成立（或跨时期冲突），请在对应规则末尾标注"
        "适用时期（如「（巴别塔时期）」「（上岛后）」），不要强行抹平角色的成长变化。",
        "6. **详细模板与示例格式**：可参考 `tools/_prompts/knowledge_builder.md` 与 `tools/_prompts/persona_builder.md`"
        "中的字段要求（无需再运行 data_injector 或多个统计脚本，本简报已包含其输出）。",
    ]


def format_brief_markdown(output_dir: str | Path, slug: str = "", max_per_group: int = 4) -> str:
    """读取 ``output_dir`` 下的工具产物，编译为 Markdown 简报文本（纯函数，不落盘）。"""
    out = Path(output_dir)
    context_raw = load_json_safe(out / "context.json")
    context = _as_dict(context_raw)
    od_raw = load_json_safe(out / "operator_data.json")
    od = _as_dict(od_raw)
    meta = _as_dict(load_json_safe(out / "meta.json"))
    pv_report = _as_dict(load_json_safe(out / "persona_validation.json"))
    canon_report = _as_dict(load_json_safe(out / "validation.json"))

    name = _clean_text(context.get("character")) or _clean_text(od.get("name_zh")) or _clean_text(meta.get("name"))
    resolved_slug = _clean_text(slug) or _clean_text(meta.get("slug")) or _clean_text(od.get("slug")) or out.name
    if not name:
        name = resolved_slug

    lines_raw = _as_list(context.get("annotated_lines"))
    samples = select_voice_samples(lines_raw, max_per_group=max_per_group)

    missing: list[str] = []
    for fname in ("knowledge.md", "persona.md"):
        p = out / fname
        try:
            if not p.is_file() or p.stat().st_size == 0:
                missing.append(fname)
        except OSError:
            missing.append(fname)

    parts: list[str] = [
        f"# {name}（{resolved_slug}）角色蒸馏写作简报",
        "",
        f"> 由 `agent_brief.py` 自动汇总工具链产物。台词样本池 {len(lines_raw)} 条；"
        f"当前待补正文：{('、'.join(missing)) if missing else '无（两份正文均已非空）'}。",
        "",
    ]
    if not context or not lines_raw:
        parts += [
            "> ⚠️ 当前目录尚未就绪 `context.json` 或缺少标注台词（可能尚未完成 annotate 步骤）。"
            "以下仅包含已有基础资料与骨架提示，正式成文前请先运行 `pipeline.py` 完成 fetch/annotate/analyze。",
            "",
        ]

    parts += ["## 0. 写作硬契约（动笔前必读）", ""]
    parts += _format_contract(name, missing)

    parts += ["", "## 1. 角色基础资料卡", ""]
    parts += _format_basic_profile(od, meta)

    parts += ["", "## 2. 本轮优先修订清单（校验反馈）", ""]
    parts += _format_feedback(pv_report, canon_report)

    parts += ["", "## 3. 量化约束数据（实测统计，必须遵守）", ""]
    parts.append(_format_quantitative(out))

    parts += [
        "",
        "## 4. 原声台词证据库（模仿真实语感）",
        "",
        "> 以下均为角色真实台词（已剔除第三人称档案说明与过短语气碎片）。写 Layer 2 示例和 Layer 4 关系口吻时，"
        "请参照其用词、句长与停顿节奏；需要更多上下文时，可在 `context.json` 的 `annotated_lines` 中按方括号 ID 检索。",
        "",
    ]
    bucket_titles = (
        ("by_interlocutor", "### 4.1 面对不同对话对象时的语气差异（用于 Layer 4）"),
        ("by_speech_act", "### 4.2 不同话语行为下的典型表达（用于 Layer 0 / Layer 2）"),
        ("by_situation", "### 4.3 不同场景类型下的表达方式（用于 Layer 2 情绪变化）"),
    )
    any_sample = False
    for key, heading in bucket_titles:
        groups = samples.get(key, [])
        if not groups:
            continue
        any_sample = True
        parts.append(heading)
        parts.append("")
        for group_title, picked in groups:
            parts.append(f"**{group_title}**")
            parts.extend(_format_sample(line) for line in picked)
            parts.append("")
    if not any_sample:
        parts += ["（暂无可抽样的有效原声台词，示例创作时请保守处理并标注推断来源。）", ""]

    timeline_rows = _format_timeline(context)
    if timeline_rows:
        parts += ["## 5. 时期时间线骨架", ""] + timeline_rows + [""]

    safe_name = str(name).replace('"', "").replace("\n", " ").replace("\r", " ")
    safe_slug = (
        "".join(ch for ch in str(resolved_slug).lower() if ch in "abcdefghijklmnopqrstuvwxyz0123456789-") or "operator"
    )
    parts += [
        "## 6. 写完后的自检闭环",
        "",
        "保存 `knowledge.md` 与 `persona.md` 后，运行以下命令重算校验并刷新 `SKILL.md` 核心摘要与本简报：",
        "",
        "```bash",
        (
            f'python3 tools/pipeline.py --name "{safe_name}" --slug "{safe_slug}" '
            f'--output-dir "{out}" --resume --strict --json'
        ),
        "```",
        "",
        "- 若退出码非 0：读取 `persona_validation.json` / `validation.json` 或重看上方「第 2 节」更新后的反馈，"
        "针对性修改 `persona.md` 的规则表述（必要时为规则补充时期条件），再次执行上述命令直至通过。",
        "- 若退出码为 0：说明正文已齐备且严格校验通过，工具链会自动把 `persona.md` 的核心底线同步进 `SKILL.md`"
        " 并把 `meta.json` 的 `delivery_status` 更新为 `ready`。",
        "",
    ]
    return "\n".join(parts)


def build_agent_brief(
    slug: str,
    base_dir: str | None = None,
    output_dir: str | Path | None = None,
    max_per_group: int = 4,
    write: bool = True,
) -> dict[str, Any]:
    """构建角色写作简报；``write=True`` 时原子写入 ``<output_dir>/agent_brief.md``。

    Args:
        slug: 角色 slug（仅用于标识与默认路径推导）。
        base_dir: ``operators/`` 基础目录；未传 ``output_dir`` 时使用 ``base_dir/<slug>``。
        output_dir: 直接指定角色产物目录（优先于 ``base_dir/<slug>``，兼容自定义 ``--output-dir``）。
        max_per_group: 每个分组抽样的原声上限条数。
        write: 是否将简报写入磁盘；``False`` 时只返回文本内容。

    Returns:
        结果字典：``ok``、``slug``、``path``、``text``、``char_count``、``has_context`` 等。
    """
    clean_slug = validate_slug(str(slug or "").strip())
    root = (
        Path(output_dir)
        if output_dir is not None
        else (Path(base_dir) if base_dir is not None else assets.default_base_dir()) / clean_slug
    )
    if not root.is_dir():
        return {"ok": False, "slug": clean_slug, "error": f"角色目录不存在：{root}"}

    has_context = (root / "context.json").is_file()
    text = format_brief_markdown(root, slug=clean_slug, max_per_group=max_per_group)
    target = root / "agent_brief.md"
    if write:
        atomic_write_text(target, text)
    return {
        "ok": True,
        "slug": clean_slug,
        "path": str(target) if write else None,
        "text": text,
        "char_count": len(text),
        "has_context": has_context,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="生成面向 AI 成文/修订的角色证据简报（agent_brief.md）")
    parser.add_argument("--slug", required=True, help="角色 slug（如 w、te-lei-xi-ya）")
    parser.add_argument("--base-dir", help="operators 根目录（默认自动探测项目 operators/）")
    parser.add_argument("--output-dir", help="直接指定角色产物目录（优先于 base_dir/<slug>）")
    parser.add_argument("--max-per-group", type=int, default=4, help="每组原声抽样上限（默认 4）")
    parser.add_argument("--stdout", action="store_true", help="将简报 Markdown 直接输出到 stdout（同时仍写盘）")
    parser.add_argument("--no-write", action="store_true", help="只生成文本不写盘（隐含输出到 stdout）")
    args = parser.parse_args()

    if args.max_per_group < 1:
        cli.fail_usage("--max-per-group 必须 ≥ 1")

    try:
        result = build_agent_brief(
            args.slug,
            base_dir=args.base_dir,
            output_dir=args.output_dir,
            max_per_group=args.max_per_group,
            write=not args.no_write,
        )
    except ValueError as exc:
        cli.fail_usage(str(exc))

    if not result.get("ok"):
        cli.fail_usage(str(result.get("error") or "生成简报失败"))

    if args.stdout or args.no_write:
        cli.safe_print(result["text"])
    else:
        cli.safe_print(f"已生成证据简报：{result['path']}（{result['char_count']} 字符）")


if __name__ == "__main__":
    main()
