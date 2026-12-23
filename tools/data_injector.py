#!/usr/bin/env python3
"""
数据注入器 - 将工具输出的量化数据格式化为 Prompt 可用的数据上下文

职责：
1. 读取 operators/{slug}/ 下的所有分析 JSON 文件
2. 将量化数据格式化为结构化的 Markdown 数据上下文
3. 输出可直接嵌入 persona_builder.md / knowledge_builder.md 的数据段

使用方式：
    python -m tools.data_injector --slug theresa
    python -m tools.data_injector --slug theresa --section fingerprint
    python -m tools.data_injector --slug theresa --section relationships

契约说明（关键）：
    relationship_graph 写入的是 annotated_relations[{from, to, type, confidence, sources}]，
    而旧版 data_injector 只读 target/strength/evidence_count → 关系段退化为
    「未知：trust（强度 0.00，0 条证据）」。本模块对两组字段做双读：
    新字段优先、旧字段兜底，旧调用方（含旧测试数据）输出保持不变。

失败返回非 0，见 CHANGELOG 3.6.0。
"""

import argparse
import sys
from pathlib import Path

# 确保 tools 目录在 import 路径中（支持脚本运行与包导入两种方式）
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from typing import cast

import assets
import cli
from artifacts import ARTIFACT
from constants import ACT_TYPE_LABELS, CONFIDENCE_TO_STRENGTH
from shared_utils import atomic_write_text, load_json_safe, validate_slug


def load_json(path: Path) -> dict | list | None:
    """安全加载 JSON 文件（内部走 read_text_utf8，BOM/GB18030 不再崩溃）"""
    data: dict | list | None = load_json_safe(path)
    return data


def _is_number(value) -> bool:
    """判断是否为数字（排除 bool：bool 是 int 的子类）"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _resolve_target(relation: dict) -> str:
    """双读关系对象名：to（新）→ target → name"""
    for key in ("to", "target", "name"):
        value = relation.get(key)
        if isinstance(value, str) and value:
            return value
    return "未知"


def _resolve_relation_type(relation: dict) -> str:
    """双读关系类型：type（新）→ relation_type"""
    for key in ("type", "relation_type"):
        value = relation.get(key)
        if isinstance(value, str) and value:
            return value
    return "未知"


def _resolve_strength(relation: dict) -> float:
    """双读关系强度：strength（数字直用）→ confidence（字符串经映射）"""
    strength = relation.get("strength")
    if _is_number(strength):
        return float(cast(float, strength))

    confidence = relation.get("confidence")
    if _is_number(confidence):
        return float(cast(float, confidence))
    if isinstance(confidence, str):
        mapped: float = CONFIDENCE_TO_STRENGTH.get(confidence.lower(), 0.0)
        return mapped
    return 0.0


def _resolve_evidence_count(relation: dict) -> int:
    """双读证据数：len(sources)（新）→ evidence_count → count"""
    sources = relation.get("sources")
    if isinstance(sources, list) and sources:
        return len(sources)
    for key in ("evidence_count", "count"):
        value = relation.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _as_list(value: object) -> list:
    """容错取列表：None / 字符串 / 其它类型一律视为空列表"""
    return value if isinstance(value, list) else []


def _as_dict(value: object) -> dict:
    """容错取字典：None / 列表 / 其它类型一律视为空字典"""
    return value if isinstance(value, dict) else {}


def _fmt_num(value: object, default: float = 0.0) -> float:
    """把可能是 None / 字符串的数值安全转成 float"""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _distribution(data: dict, key: str) -> dict:
    """双读分布统计：优先 stats.<key>，回退顶层 <key>"""
    stats = data.get("stats")
    if isinstance(stats, dict):
        value = stats.get(key)
        if isinstance(value, dict) and value:
            return value
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _get_fingerprint_dim(data: dict, dim_key: str) -> dict:
    """从对话指纹数据中提取某个维度，兼容两种结构：
    - 嵌套结构（context 模式输出）：data["global"]["dimensions"]["1_sentence_length"]
    - 扁平结构（传统模式输出）：data["sentence_length"]
    """
    # load_json 可能返回 list / None（非法结构），此处统一退化
    if not isinstance(data, dict):
        return {}

    # 嵌套结构
    global_data = data.get("global", {})
    dimensions = global_data.get("dimensions", {}) if isinstance(global_data, dict) else {}
    if isinstance(dimensions, dict):
        if dim_key in dimensions:
            dim_value = dimensions[dim_key]
            return dim_value if isinstance(dim_value, dict) else {}
        # 按数字前缀匹配（如 "1_sentence_length"）
        for k, v in dimensions.items():
            if k.endswith(dim_key) or dim_key in k:
                return v if isinstance(v, dict) else {}
    # 扁平结构
    flat = data.get(dim_key, {})
    return flat if isinstance(flat, dict) else {}


def format_fingerprint(data: dict) -> str:
    """格式化对话指纹数据（兼容嵌套与扁平两种结构）"""
    if not data or not isinstance(data, dict):
        return "（对话指纹数据不可用）"

    lines = ["### 对话指纹数据（来自 dialogue_fingerprint 8 维度分析）\n"]

    # 维度 1: 句式长度
    sl = _get_fingerprint_dim(data, "sentence_length")
    if sl:
        p = _as_dict(sl.get("percentiles"))
        lines.append(
            f"- **句式长度**：{sl.get('type', '未知')}，"
            f"中位数 {sl.get('median', p.get('p50', '?'))} 字，"
            f"P25={p.get('p25', '?')} / P75={p.get('p75', '?')}，"
            f"变异系数 CV={sl.get('cv', '?')}（节奏{sl.get('rhythm', '?')}）"
        )

    # 维度 2: 停顿习惯
    pm = _get_fingerprint_dim(data, "pause_markers")
    if pm:
        lines.append(
            f"- **停顿习惯**：省略号频率 {pm.get('ellipsis_pct', 0)}%，"
            f"感叹号频率 {pm.get('exclamation_pct', 0)}%，"
            f"问号频率 {pm.get('question_pct', 0)}%"
        )

    # 维度 3: 自称模式
    sr = _get_fingerprint_dim(data, "self_reference")
    if sr:
        primary = sr.get("primary", "未知")
        freq = sr.get("frequency_per_line", 0)
        lines.append(f"- **自称**：主要使用「{primary}」，频率 {freq} 次/句")

    # 维度 4: 情感光谱
    em = _get_fingerprint_dim(data, "emotion_vocabulary")
    if not em:
        em = _get_fingerprint_dim(data, "emotion")
    if em:
        dominant = em.get("dominant", "未知")
        breadth = em.get("breadth", 0)
        spectrum = em.get("spectrum") or em.get("spectrum_pct")
        top3 = (
            sorted(spectrum.items(), key=lambda x: _fmt_num(x[1]), reverse=True)[:3]
            if isinstance(spectrum, dict) and spectrum
            else []
        )
        top3_str = "、".join(f"{k}({v})" for k, v in top3) if top3 else "无"
        lines.append(f"- **情感光谱**：主导情感「{dominant}」，情感谱系宽度 {breadth}，Top3: {top3_str}")

    # 维度 5: 修辞偏好
    rh = _get_fingerprint_dim(data, "rhetoric_patterns")
    if not rh:
        rh = _get_fingerprint_dim(data, "rhetoric")
    if rh:
        lines.append(
            f"- **修辞偏好**：反问 {rh.get('rhetorical_question_pct', 0)}%，"
            f"比喻 {rh.get('metaphor_pct', 0)}%，"
            f"排比 {rh.get('parallelism_pct', 0)}%"
        )

    # 维度 6: 称呼模式
    addr = _get_fingerprint_dim(data, "address_pattern")
    if not addr:
        addr = _get_fingerprint_dim(data, "address_patterns")
    if addr:
        primary_addr = addr.get("pattern", addr.get("primary", "未知"))
        lines.append(f"- **称呼模式**：{primary_addr}")

    # 维度 7: 自然意象（新结构字段为 density / interpretation，兼容旧字段名）
    ni = _get_fingerprint_dim(data, "natural_imagery")
    if ni:
        density = ni.get("density", ni.get("density_per_line", 0))
        level = ni.get("interpretation") or ni.get("density_level", "未知")
        lines.append(f"- **自然意象**：{level}（{density} 个/句）")

    # 维度 8: 口头禅
    cp = _get_fingerprint_dim(data, "catchphrases")
    if cp:
        phrases = [p for p in _as_list(cp.get("signature_phrases")) if isinstance(p, dict) and p.get("phrase")]
        if phrases:
            top5 = phrases[:5]
            phrases_str = "、".join(f"「{p['phrase']}」({p.get('count', '?')}次)" for p in top5)
            lines.append(f"- **口头禅/标志性短语**：{phrases_str}")

    # 综合摘要
    summary = data.get("summary")
    if not summary:
        summary = _as_dict(data.get("global")).get("summary")
    if summary:
        if isinstance(summary, str):
            lines.append(f"\n**综合画像**：{summary}")
        elif isinstance(summary, dict):
            desc = summary.get("overall_description", "") or summary.get("description", "")
            if desc:
                lines.append(f"\n**综合画像**：{desc}")

    return "\n".join(lines)


def format_speech_acts(data: dict) -> str:
    """格式化话语行为分析数据"""
    if not data or not isinstance(data, dict):
        return "（话语行为数据不可用）"

    lines = ["### 话语行为数据（来自 speech_act_analyzer）\n"]

    # 行为模式（新结构字段为 rule，兼容旧 description）
    patterns = [p for p in _as_list(data.get("behavioral_patterns")) if isinstance(p, dict)]
    if patterns:
        lines.append("**行为模式**：")
        for p in patterns:
            conf = _fmt_num(p.get("confidence", 0))
            if conf >= 0.5:
                desc = p.get("description") or p.get("rule") or p.get("pattern", "")
                lines.append(f"- [{conf:.0%}置信度] {desc}")

    # 行为链（旧结构字段）
    chains = [c for c in _as_list(data.get("behavioral_chains")) if isinstance(c, dict)]
    if chains:
        lines.append("\n**行为链**（角色特有的行为序列）：")
        for chain in chains[:5]:
            seq = _as_list(chain.get("sequence"))
            count = chain.get("count", 0)
            seq_str = " → ".join(str(s) for s in seq)
            lines.append(f"- {seq_str}（出现 {count} 次）")

    # 行为类型分布：新结构为 global（比例）+ global_raw（计数），旧结构为 type_distribution
    dist_raw = data.get("type_distribution")
    dist = dist_raw if isinstance(dist_raw, dict) else {}
    raw_raw = data.get("global_raw")
    raw = raw_raw if isinstance(raw_raw, dict) else {}
    if not dist:
        g_raw = data.get("global")
        dist = g_raw if isinstance(g_raw, dict) else {}
    if dist:
        lines.append("\n**行为类型分布**：")
        sorted_types = sorted(dist.items(), key=lambda x: _fmt_num(x[1]), reverse=True)
        for t, v in sorted_types[:5]:
            label = ACT_TYPE_LABELS.get(t, t)
            if t in raw:
                total = sum(_fmt_num(rv) for rv in raw.values()) or 1.0
                pct = _fmt_num(raw.get(t, 0)) / total * 100
                lines.append(f"- {label}（{t}）: {_fmt_num(raw.get(t, 0)):.0f} 次（{pct:.1f}%）")
            elif isinstance(v, float) and v <= 1.0:
                lines.append(f"- {label}（{t}）: {v * 100:.1f}%")
            else:
                lines.append(f"- {label}（{t}）: {v} 次")

    return "\n".join(lines)


def format_relationships(data: dict) -> str:
    """格式化关系图谱数据

    兼容两种数据来源：
    - context.json 的 annotated_relations / relation_trajectories（语境化模式）
    - 独立 relationships.json 的 relations / evolutions（传统模式，旧测试兼容）
    """
    if not data or not isinstance(data, dict):
        return "（关系图谱数据不可用）"

    lines = ["### 关系图谱数据（来自 relationship_graph）\n"]

    # 关系列表：优先 annotated_relations，回退 relations
    raw_relations = _as_list(data.get("annotated_relations")) or _as_list(data.get("relations"))
    relations = [r for r in raw_relations if isinstance(r, dict)]
    if relations:
        lines.append("**核心关系**：")
        for r in relations[:10]:
            target = _resolve_target(r)
            rel_type = _resolve_relation_type(r)
            strength = _resolve_strength(r)
            evidence = _resolve_evidence_count(r)
            lines.append(f"- **{target}**：{rel_type}（强度 {strength:.2f}，{evidence} 条证据）")

    # 关系演变合并到同一个标题下（避免旧版连续输出两段「**关系演变**：」重复标题）
    evo_lines: list[str] = []
    evolutions = (
        _as_list(data.get("relation_trajectories"))
        or _as_list(data.get("evolutions"))
        or _as_list(data.get("trajectories"))
    )
    for e in evolutions[:5]:
        evolution = _as_dict(e)
        # 旧格式 evolutions: {pair, direction, delta, from_phase, to_phase}
        if "pair" in evolution or "direction" in evolution:
            pair = (
                evolution.get("pair") or evolution.get("target") or evolution.get("name") or _resolve_target(evolution)
            )
            direction = evolution.get("direction", "")
            delta = _fmt_num(evolution.get("delta"))
            from_phase = evolution.get("from_phase", "")
            to_phase = evolution.get("to_phase", "")
            evo_lines.append(f"- {pair}：{from_phase} → {to_phase}，关系{direction}（变化量 {delta:+.2f}）")
        # 新格式 relation_trajectories / evolutions（兼容 to / from→to 字段）
        else:
            target = _resolve_target(evolution)
            trajectory = _as_list(evolution.get("trajectory"))
            if trajectory:
                traj_str = " → ".join(
                    f"{_as_dict(t).get('phase', '?')}({_fmt_num(_as_dict(t).get('strength')):.2f})" for t in trajectory
                )
                evo_lines.append(f"- {target}：{traj_str}")
            elif evolution.get("summary"):
                evo_lines.append(f"- {target}：{evolution.get('summary')}")

    # 行内演变轨迹（annotated_relations 条目自带的 trajectory 文本）
    traj_entries = [r for r in relations if r.get("trajectory")]
    for r in traj_entries[:5]:
        evo_lines.append(f"- {_resolve_target(r)}（{_resolve_relation_type(r)}）：{r['trajectory']}")

    if evo_lines:
        lines.append("\n**关系演变**：")
        lines.extend(evo_lines)

    if not relations and not evo_lines:
        lines.append("- （未检测到显著关系，建议补充剧情数据）")

    return "\n".join(lines)


def format_temporal(data: dict) -> str:
    """格式化时序切片数据（匹配 temporal_slicer 实际输出结构）"""
    if not data or not isinstance(data, dict):
        return "（时序切片数据不可用）"

    lines = ["### 时序演变数据（来自 temporal_slicer）\n"]

    # 情感弧线
    arc = data.get("emotion_arc")
    if arc and isinstance(arc, dict):
        arc_type = arc.get("arc", "未知")
        desc = arc.get("description", "")
        trajectory = arc.get("trajectory", [])
        lines.append(f"- **情感弧线**：{arc_type}")
        if desc:
            lines.append(f"  {desc}")
        if isinstance(trajectory, list) and trajectory:
            traj_str = " → ".join(f"{_fmt_num(v):.2f}" for v in trajectory)
            lines.append(f"  轨迹：{traj_str}")
    else:
        lines.append("- **情感弧线**：数据不足或未检测")

    # 时序规则
    rules = _as_list(data.get("temporal_rules"))
    if rules:
        lines.append("\n**时序演变规则**：")
        for rule in rules[:8]:
            rule_data = _as_dict(rule)
            rule_text = rule_data.get("rule", rule_data.get("description", ""))
            confidence = _fmt_num(rule_data.get("confidence"))
            if rule_text:
                lines.append(f"- {rule_text}（置信度 {confidence:.2f}）")
    else:
        # 没有规则时说明原因：时期切片不足，或切片多数行只是默认时期归属
        skipped = _as_dict(data.get("rules_skipped"))
        reason = "；".join(f"{k}: {v}" for k, v in skipped.items())
        lines.append("\n**时序演变规则**：无（" + (reason or "可对比的时期切片不足") + "）")

    # 切片指标：slices 是 {phase: {metrics, line_count}} 结构
    slices = _as_dict(data.get("slices"))
    if slices:
        lines.append("\n**各时期关键指标**：")
        for phase, sdata in slices.items():
            entry = _as_dict(sdata)
            m = _as_dict(entry.get("metrics"))
            ellipsis = _fmt_num(m.get("ellipsis_pct"))
            avg_len = _fmt_num(m.get("avg_sentence_length", m.get("avg_length")))
            line_count = entry.get("line_count", 0)
            lines.append(f"- {phase}：{line_count} 条对话，省略号 {ellipsis}%，平均句长 {avg_len} 字")

    return "\n".join(lines)


def format_context(data: dict) -> str:
    """格式化语境标注数据"""
    if not data or not isinstance(data, dict):
        return "（语境标注数据不可用）"

    lines = ["### 语境标注数据（来自 context_annotator）\n"]

    # 场景分布（双读：stats.situation_distribution 优先，回退顶层）
    situations = _distribution(data, "situation_distribution")
    if situations:
        lines.append("**场景分布**：")
        sorted_sit = sorted(situations.items(), key=lambda x: _fmt_num(x[1]), reverse=True)
        for sit, count in sorted_sit[:5]:
            lines.append(f"- {sit}: {count} 条")

    # 对象分布（双读：stats.interlocutor_distribution 优先，回退顶层）
    interlocutors = _distribution(data, "interlocutor_distribution")
    if interlocutors:
        lines.append("\n**对话对象分布**：")
        sorted_int = sorted(interlocutors.items(), key=lambda x: _fmt_num(x[1]), reverse=True)
        for person, count in sorted_int[:5]:
            lines.append(f"- {person}: {count} 条")

    return "\n".join(lines)


def generate_data_context(slug: str, base_dir: str | None = None, sections: list[str] | None = None) -> str:
    """
    生成完整的数据上下文

    Args:
        slug: 角色 slug
        base_dir: 基础目录；``None``（默认）时用 ``assets.default_base_dir()``
            （``ARKNIGHTS_OPERATORS_DIR`` → ``<项目根>/operators`` → ``./operators``）
        sections: 要包含的数据段（None=全部）

    Returns:
        格式化的 Markdown 数据上下文
    """
    root_dir = Path(base_dir) if base_dir else assets.default_base_dir()
    # 路径穿越防护：slug 不能含路径分隔符或为 . / ..（非法时返回错误字符串，保持返回 str 契约）
    if not isinstance(slug, str) or not slug.strip() or slug.strip() in (".", "..") or "/" in slug or "\\" in slug:
        return f"错误：非法的角色 slug {slug!r}"
    slug = slug.strip()
    operator_dir = root_dir / slug
    if not operator_dir.is_dir():
        return f"错误：角色目录 {operator_dir} 不存在"

    all_sections = {
        "fingerprint": (ARTIFACT.FINGERPRINT, format_fingerprint),
        "speech_acts": (ARTIFACT.SPEECH_PROFILE, format_speech_acts),
        "relationships": (ARTIFACT.CONTEXT, format_relationships),
        "temporal": (ARTIFACT.TEMPORAL, format_temporal),
        "context": (ARTIFACT.CONTEXT, format_context),
    }

    if sections is None:
        sections = list(all_sections.keys())

    header = f"## 量化分析数据上下文（{slug}）\n"
    header += "> 以下数据来自角色实际对话的量化分析，**生成 Persona/Knowledge 时必须严格遵守这些数据约束**。\n\n"

    parts = [header]

    # relationships 默认读 context.json；若 analyze 阶段已产出含完整 annotated_relations 的
    # 独立关系图谱（relationship_graph.json），优先消费它（信息更全，含 global_graph / trajectories），
    # 文件不存在或未内嵌边列表时自动回退 context.json，兼容只有 context.json 的旧目录。
    file_cache: dict[str, dict | list | None] = {}
    relations_preferred_path = operator_dir / ARTIFACT.RELATIONS
    for section_name in sections:
        if section_name not in all_sections:
            continue
        filename, formatter = all_sections[section_name]
        filepath = operator_dir / filename
        if section_name == "relationships" and relations_preferred_path.is_file():
            key_pref = str(relations_preferred_path)
            if key_pref not in file_cache:
                file_cache[key_pref] = load_json(relations_preferred_path)
            pref_data = file_cache[key_pref]
            if isinstance(pref_data, dict) and (
                _as_list(pref_data.get("annotated_relations")) or _as_list(pref_data.get("relations"))
            ):
                filepath = relations_preferred_path
        key = str(filepath)
        if key not in file_cache:
            file_cache[key] = load_json(filepath)
        data = file_cache[key]
        if data:
            parts.append(formatter(cast(dict, data)))
            parts.append("")  # 空行分隔

    return "\n".join(parts)


def main():
    """CLI 入口

    失败返回非 0，见 CHANGELOG 3.6.0（stdout 文本内容不变，只是退出码变化）。
    """
    parser = argparse.ArgumentParser(description="数据注入器 - 格式化工具输出为 Prompt 数据上下文")
    parser.add_argument("--slug", required=True, help="角色 slug")
    parser.add_argument("--base-dir", default=None, help="基础目录（默认 <项目根>/operators）")
    parser.add_argument(
        "--section",
        action="append",
        choices=["fingerprint", "speech_acts", "relationships", "temporal", "context"],
        help="只输出指定数据段（可多次指定）",
    )
    parser.add_argument("--output", help="输出文件路径（默认 stdout）")

    args = parser.parse_args()

    try:
        clean_slug = validate_slug(args.slug)
    except ValueError as exc:
        cli.fail_usage(f"非法的 --slug：{exc}")
        return

    operator_dir = (Path(args.base_dir) if args.base_dir else assets.default_base_dir()) / clean_slug

    # 角色目录不存在是前置错误：generate_data_context 此时返回的是一句
    # 「错误：角色目录 … 不存在」的**文本**，旧实现照样把它写进 --output 文件，
    # 下游（生成 persona/knowledge 的 Agent）会把错误文案当成有效数据上下文读进去。
    # 因此先判定，失败时不落盘任何文件。
    if not operator_dir.is_dir():
        message = f"错误：角色目录 {operator_dir} 不存在"
        print(message, file=sys.stderr)
        cli.finish({"success": False, "error": message})

    result = generate_data_context(
        slug=clean_slug,
        base_dir=args.base_dir,
        sections=args.section,
    )

    if args.output:
        atomic_write_text(args.output, result)
        print(f"数据上下文已写入: {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(result if result.endswith("\n") else result + "\n")

    cli.finish({"success": True})


if __name__ == "__main__":
    main()
