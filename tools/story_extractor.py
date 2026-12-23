#!/usr/bin/env python3
"""
剧情提取器 — 从 PRTS Wiki 剧情页面提取结构化对话

当前 game_data_parser 只能拿到档案和语音，拿不到剧情对话。
这是还原度瓶颈的最大单一来源——角色最鲜活的展现就在剧情中。

PRTS 剧情页面有两种格式：
  1. Wikitext 对话格式：'''角色名'''：台词（旧版剧情）
  2. 剧情模拟器脚本格式：[name="角色名"]对话内容（新版活动如 BB/巴别塔）

剧情页面结构：
  - 活动页（如"巴别塔"）列出关卡链接
  - 关卡页（如"BB-ST-1"）→ redirect → "BB-ST-1 未完成的告别"
  - 剧情 NBT 子页面："BB-ST-1 未完成的告别/NBT" 包含对话脚本

用法：
    # 提取指定关卡/剧情页面中某角色的对话
    python3 story_extractor.py --chapter "BB-ST-3 灵魂尽头/NBT" --character 特蕾西娅

    # 提取多个页面
    python3 story_extractor.py \
        --chapter "BB-ST-1 未完成的告别/NBT" \
        --chapter "BB-ST-3 灵魂尽头/NBT" \
        --character 特蕾西娅

    # 指定输出文件
    python3 story_extractor.py --chapter "BB-9/NBT" --character 特蕾西娅 --output /tmp/story.json

输出：JSON，包含该角色在指定章节中的所有对话，带场景与时期标注
"""

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import cast

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from constants import (
    ACTIVITY_PHASE_MAP,
    SCENE_HEADER_RE,
    SCRIPT_DIALOGUE_RE,
    SITUATION_KEYWORDS,
    WIKITEXT_DIALOGUE_RE,
    chapter_code_to_phase,
)
from prts_client import fetch_page_wikitext
from prts_client import is_offline as _prts_is_offline
from shared_utils import atomic_write_text, setup_logging

logger = setup_logging("story_extractor")

# 剧情跳转模板的完整名称前缀（{{剧情跳转|...}} 与 {{剧情跳转/关卡|...}}）
_JUMP_TEMPLATE_RE = re.compile(r"\{\{\s*剧情跳转(?:/关卡)?(?=[\s|}])")
_STORY_SUBPAGE_SUFFIX_RE = re.compile(r"/(?:BEG\d*|END\d*|NBT)$")

# 导入自动推断引擎（可选依赖：缺失时退化为基础时期推断）
try:
    from phase_inferrer import (
        infer_phase as _infer_phase_auto,  # noqa: F401  (optional dependency)
    )
    from phase_inferrer import (
        infer_phase_from_activity_meta,
        infer_phase_from_chapter_code,  # noqa: F401  (optional dependency)
    )

    HAS_PHASE_INFERRER = True
except ImportError:
    HAS_PHASE_INFERRER = False

# 剧情模拟器脚本中的叙述行（不带 name= 的纯文本行）
# 格式：直接在 [dialog] 或 [Delay] 之间出现的中文文本
SCRIPT_NARRATION_RE = re.compile(r"^[^\[\]{|}<>/]+$", re.MULTILINE)

# 括号内动作/神态
NARRATION_RE = re.compile(r"[（(](.+?)[）)]")

# 脚本中的舞台指令（需要跳过的行）
SCRIPT_DIRECTIVE_RE = re.compile(
    r"^\s*\["
    r"(?!name=)"
    r"|^\s*\{\{"
    r"|^\s*\|"
    r"|^\s*<"
    r"|^\s*$",
    re.MULTILINE,
)

# 需要从对话文本中清洗的脚本标记
SCRIPT_NOISE_RE = re.compile(
    r"\[charslot[^\]]*\]|\[Camera[^\]]*\]|\[Image[^\]]*\]|\[Background[^\]]*\]"
    r"|\[PlaySound[^\]]*\]|\[playsound[^\]]*\]|\[playMusic[^\]]*\]"
    r"|\[stopmusic\]|\[StopMusic[^\]]*\]|\[SoundVolume[^\]]*\]"
    r"|\[Blocker[^\]]*\]|\[Delay[^\]]*\]|\[dialog\]|\[Dialog\]"
    r"|\[Decision[^\]]*\]|\[Predicate[^\]]*\]|\[PredicateReferences[^\]]*\]"
    r"|\[HEADER[^\]]*\]|\[Sticker[^\]]*\]|\[subtitle[^\]]*\]"
    r"|\[showitem[^\]]*\]|\[Hideitem[^\]]*\]"
    r"|\[character[^\]]*\]|\[Character[^\]]*\]"
    r"|\[action[^\]]*\]|\[MoveScreen[^\]]*\]"
    r"|\[PlayMusic[^\]]*\]|\[StopMusic[^\]]*\]"
    r"|\[soundchannel[^\]]*\]|\[SoundChannel[^\]]*\]"
    r"|\[delay[^\]]*\]|\[Delay[^\]]*\]"
)


# ──────────────────────────────────────────────
# PRTS API（直接使用 prts_client 统一客户端）
# ──────────────────────────────────────────────


def _split_top_level_pipes(text: str) -> list[str]:
    """按顶层 ``|`` 切分模板片段（跟踪 ``{{}}`` 与 ``[[]]`` 深度，不中途遇 ``}}`` 退出）"""
    parts: list[str] = []
    cur: list[str] = []
    brace_depth = 0
    link_depth = 0
    i = 0
    while i < len(text):
        if text.startswith("{{", i):
            brace_depth += 1
            cur.append("{{")
            i += 2
            continue
        if text.startswith("}}", i):
            if brace_depth > 0:
                brace_depth -= 1
            cur.append("}}")
            i += 2
            continue
        if text.startswith("[[", i):
            link_depth += 1
            cur.append("[[")
            i += 2
            continue
        if text.startswith("]]", i):
            if link_depth > 0:
                link_depth -= 1
            cur.append("]]")
            i += 2
            continue
        ch = text[i]
        if ch == "|" and brace_depth == 0 and link_depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def _iter_jump_template_bodies(wikitext: str) -> list[tuple[str, str]]:
    """提取所有 ``{{剧情跳转...}}`` 与 ``{{剧情跳转/关卡...}}`` 的 (模板全名, 参数体)，支持嵌套闭合"""
    text = re.sub(r"<!--.*?-->", "", wikitext, flags=re.DOTALL)
    out: list[tuple[str, str]] = []
    pos = 0
    while True:
        m = _JUMP_TEMPLATE_RE.search(text, pos)
        if not m:
            break
        # 读取模板名到首个顶层 |、换行或 }}
        name_end = m.end()
        while name_end < len(text) and text[name_end] not in "|\n} \t":
            name_end += 1
        tpl_full_name = text[m.start() + 2 : name_end].strip()
        depth = 1
        i = m.end()
        body_start = m.end()
        close_pos = -1
        while i < len(text) and depth > 0:
            n_open = text.find("{{", i)
            n_close = text.find("}}", i)
            if n_close == -1:
                break
            if n_open != -1 and n_open < n_close:
                depth += 1
                i = n_open + 2
            else:
                depth -= 1
                i = n_close + 2
                if depth == 0:
                    close_pos = n_close
                    break
        if close_pos != -1:
            out.append((tpl_full_name, text[body_start:close_pos]))
            pos = close_pos + 2
        else:
            break
    return out


def _extract_story_jump_targets(wikitext: str, base_title: str) -> list[str]:
    """从关卡/活动页的 ``剧情跳转`` 模板解析候选剧情子页面名（按剧情先后顺序排列）

    - ``{{剧情跳转|...|link=xxx/NBT}}``：优先收集显式 ``link`` 指向的子页面（支持逗号分隔多个）
    - ``{{剧情跳转/关卡|7-10|暗淡者之火}}``：以完整关名 ``<code> <name>`` 为首选前缀展开 ``/BEG``、``/END``、``/NBT``
    """
    explicit_links: list[str] = []
    bases: list[str] = []

    def _add_base(b: str) -> None:
        b = b.strip()
        if b and b not in bases:
            bases.append(b)

    for tpl_name, body in _iter_jump_template_bodies(wikitext):
        body_l = body.lstrip("\n")
        seg_src = body_l.lstrip("|") if body_l.startswith("|") else body.strip() + "}}"
        segs = _split_top_level_pipes(seg_src)

        pos_args: list[str] = []
        kv: dict[str, str] = {}
        for raw_seg in segs:
            seg = raw_seg.strip()
            if seg.endswith("}}"):
                seg = seg[:-2].strip()
            if not seg or seg == tpl_name:
                continue
            if "=" in seg:
                k, _, v = seg.partition("=")
                k = k.strip()
                v = v.strip()
                if k and not k.startswith("{") and "\n" not in k:
                    kv[k] = v
            else:
                pos_args.append(seg)

        clean_pos = [p for p in pos_args if p and "/" not in p]
        link_before = len(explicit_links)
        for lk in (kv.get("link", ""), kv.get("links", "")):
            if lk:
                for item in re.split(r"[，,;；\n]+", lk):
                    item = item.strip()
                    if item and not item.lower().startswith(("http://", "https://")):
                        explicit_links.append(item)

        # 若本模板自带显式 link，稍后把非子页后缀的 link 再展开后缀；无显式 link 才用位置参数/当前页名推 BEG/END
        has_own_link = len(explicit_links) > link_before
        if not has_own_link:
            if tpl_name.replace(" ", "") == "剧情跳转/关卡" and clean_pos:
                first = clean_pos[0]
                if re.match(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$", first):
                    if len(clean_pos) >= 2:
                        _add_base(f"{first} {clean_pos[1]}")
                    _add_base(first)
                else:
                    _add_base(first)
            else:
                _add_base(base_title)

    candidates: list[str] = []

    def _add(title: str) -> None:
        title = title.strip()
        if title and title not in candidates:
            candidates.append(title)

    # 1. 显式 link（如 xxx/NBT）最优先；非标准后缀 link 也作为候选 base 展开
    extra_bases: list[str] = []
    for lk in explicit_links:
        if _STORY_SUBPAGE_SUFFIX_RE.search(lk):
            _add(lk)
        else:
            extra_bases.append(lk)

    # 2. 用完整关名（如传入的 7-10 暗淡者之火）优先补 BEG/END/NBT
    ordered_bases: list[str] = []
    for b in [base_title, *bases, *extra_bases]:
        b = b.strip().rstrip("/")
        if b and b not in ordered_bases:
            ordered_bases.append(b)

    # 若已有显式 /NBT link，就不要为同一关名再猜 /BEG、/END（减少无效 HTTP 请求）
    explicit_nbt_bases = {lk[: -len("/NBT")] for lk in explicit_links if lk.endswith("/NBT")}
    for base in ordered_bases:
        if base in explicit_nbt_bases:
            continue
        for suffix in ("/BEG", "/END", "/NBT"):
            _add(f"{base}{suffix}")

    return candidates


def fetch_chapter_wikitext(chapter: str, _depth: int = 0) -> str:
    """获取剧情页面的 wikitext，自动跟随 redirect 并展开关卡页的 ``剧情跳转`` 子页面

    真实 PRTS 上主线/活动关卡主页（如 ``BB-ST-1 未完成的告别``、``DM-1 埋藏``）往往只有几百字节的
    关卡信息框，正文通过 ``{{剧情跳转...}}`` 指向 ``/NBT`` 或 ``/BEG`` + ``/END`` 子页面。本函数：
    - 若传入页面本身已含剧本台词（``/NBT``、``/BEG`` 等），直接返回原文；
    - 否则解析 ``剧情跳转`` 链接并抓取对应剧情子页；单个有效子页原样返回，多个子页（如 BEG+END）
      用 ``== <子页面标题> ==`` 分隔拼接，避免跨段 ``scene``/``reply_to`` 串接；
    - 离线模式下所有请求由 ``fetch_page_wikitext`` 短路返回空串，不会触网或卡住重试。

    ``_depth`` 保留向后兼容参数（限制子页面展开层级，防异常循环）。
    """
    if _depth > 3:
        logger.error("剧情子页展开深度超限: '%s'", chapter)
        return ""

    chapter = (chapter or "").strip()
    if not chapter:
        return ""

    _local_cache: dict[str, str] = {}

    def _fetch_cached(title: str) -> str:
        if title not in _local_cache:
            fetched: str = fetch_page_wikitext(title, follow_redirects=True)
            _local_cache[title] = fetched or ""
        return _local_cache[title]

    main_wt = _fetch_cached(chapter)

    # 直接剧本页：本身带 [name= 对话或旧式 '''角色'''：台词
    has_own_script = ("[name=" in main_wt or bool(WIKITEXT_DIALOGUE_RE.search(main_wt))) if main_wt else False
    if has_own_script:
        return main_wt

    # 关卡跳转页或空页面：解析剧情跳转目标并尝试候选子页
    targets = _extract_story_jump_targets(main_wt, chapter) if main_wt else []
    if not targets:
        targets = [f"{chapter}/BEG", f"{chapter}/END", f"{chapter}/NBT"]

    subpage_texts: list[tuple[str, str]] = []
    found_nbt_bases: set[str] = set()
    found_beg_bases: set[str] = set()
    active_stem: str | None = None
    attempted = 0
    # 限制每个输入页最多发起 8 次候选请求，避免异常跳转链耗尽配额
    for target_title in targets:
        if attempted >= 8:
            break
        stem = target_title[: target_title.rfind("/")] if "/" in target_title else target_title
        if active_stem is not None and stem != active_stem:
            # 首个基座已命中剧情子页后，不再去抓后备猜测基座（如已命中 "DM-1 埋藏"，不再抓 "DM-1/BEG"）
            continue
        if target_title.endswith("/NBT") and stem in found_beg_bases:
            continue
        if target_title.endswith(("/BEG", "/END")) and stem in found_nbt_bases:
            continue
        attempted += 1
        sub_wt = _fetch_cached(target_title)
        if sub_wt and ("[name=" in sub_wt or WIKITEXT_DIALOGUE_RE.search(sub_wt)):
            subpage_texts.append((target_title, sub_wt))
            if active_stem is None:
                active_stem = stem
            if target_title.endswith("/NBT"):
                found_nbt_bases.add(stem)
            elif target_title.endswith("/BEG"):
                found_beg_bases.add(stem)

    if not subpage_texts:
        logger.warning("页面 '%s' 未提取到剧本内容（已尝试 %d 个候选剧情子页）", chapter, attempted)
        return ""

    if len(subpage_texts) == 1:
        logger.info("页面 '%s' 自动定位剧情子页: '%s'", chapter, subpage_texts[0][0])
        return subpage_texts[0][1]

    def _segment_label(title: str) -> str:
        if title.endswith("/BEG"):
            return "行动前"
        if title.endswith("/END"):
            return "行动后"
        return title

    joined = "\n\n".join(f"== {_segment_label(title)} ==\n{wt}" for title, wt in subpage_texts)
    logger.info("页面 '%s' 合并 %d 个剧情子页: %s", chapter, len(subpage_texts), ", ".join(t for t, _ in subpage_texts))
    return joined


# ──────────────────────────────────────────────
# 对话提取
# ──────────────────────────────────────────────


def extract_dialogues(wikitext: str, character: str) -> list[dict]:
    """
    从 wikitext 中提取指定角色的对话，带场景标注

    自动检测页面格式：
    - 优先尝试剧情模拟器脚本格式 [name="角色名"]对话内容
    - 回退到 wikitext 对话格式 '''角色名'''：台词

    返回结构：
    [
        {
            "speaker": "特蕾西娅",
            "text": "......我在。",
            "narration": ["目光柔和"],
            "scene": "罗德岛走廊",
            "is_target": True,
            "reply_to": "博士"
        },
        ...
    ]
    """
    if not isinstance(wikitext, str) or not wikitext:
        return []
    target = (character or "").strip()
    # 先尝试剧情模拟器脚本格式 [name="角色名"]；若提取为空（混合格式页或零星残留标签），
    # 回退尝试 wikitext 格式 '''角色'''：台词，避免整页丢台词。
    results = _extract_script_dialogues(wikitext, target)
    if not results:
        results = _extract_wikitext_dialogues(wikitext, target)

    # 后处理：标注目标角色的对话对象（reply_to）
    # 正确语义：目标角色在回复「刚才对她说话的人」（上一句非目标说话人）；
    # 若连续多句都是目标角色在说，沿用本场景最近一位非目标说话人作为当前对话对象。
    # 旧实现把「下一句别人说的话的人」写进 prev["reply_to"]，把对话对象搞反了。
    last_other_by_scene: dict[str, str] = {}
    for i, curr in enumerate(results):
        scene = str(curr.get("scene") or "")
        speaker = str(curr.get("speaker") or "")
        prev = results[i - 1] if i > 0 else None
        if not curr["is_target"]:
            if speaker and speaker != "旁白":
                last_other_by_scene[scene] = speaker
            continue

        if prev and not prev["is_target"] and prev.get("scene") == scene:
            prev_speaker = str(prev.get("speaker") or "")
            if prev_speaker and prev_speaker != "旁白":
                curr["reply_to"] = prev_speaker
                continue
        curr["reply_to"] = last_other_by_scene.get(scene)

    return results


def _clean_story_wikitext(text: str) -> str:
    """清洗台词文本中的 wikitext 标记（保留 {{DrName}} 等模板渲染后的文本而非整块删除）"""
    from game_data_parser import clean_wikitext

    cleaned = clean_wikitext(text)
    # 剔除仍残留的未闭合模板碎片行
    lines = [ln.strip() for ln in cleaned.split("\n")]
    return "\n".join(ln for ln in lines if ln and ln not in ("{{", "}}", "{{}}", "|"))


def _extract_script_dialogues(wikitext: str, character: str) -> list[dict]:
    """
    从剧情模拟器脚本格式中提取对话

    格式: [name="角色名"]对话内容（直到下一个 [name= 或脚本指令）
    """
    if not isinstance(wikitext, str):
        return []
    results = []
    # 旁白按「所属场景起始位置」分桶缓存：
    # 既避免 A 场景末尾环境旁白跨场景并入 B 场景第一句台词，
    # 也不会把新场景标题之后、首句台词之前的开场旁白误清空（同名场景亦互不串扰）。
    pending_by_scene: dict[int, list[str]] = {}

    # 先提取场景标题（== 标题 == 格式）
    scene_map: dict[int, str] = {}
    for m in SCENE_HEADER_RE.finditer(wikitext):
        pos = m.start()
        title = m.group(1).strip()
        # 跳过空标题或仅含等号/空白的标题
        if not title or re.match(r"^[=\s]+$", title):
            continue
        scene_map[pos] = title
    sorted_scenes = sorted(scene_map.items())  # 循环外只排序一次，避免每条台词重复 O(n log n) 排序

    def _scene_at(position: int) -> tuple[int, str]:
        cur_key = -1
        cur_title = "未标注场景"
        for scene_pos, scene_title in sorted_scenes:
            if scene_pos <= position:
                cur_key = scene_pos
                cur_title = scene_title
            else:
                break
        return cur_key, cur_title

    # 提取 [name="xxx"] 对话行
    for m in SCRIPT_DIALOGUE_RE.finditer(wikitext):
        raw_speaker = m.group(1).strip()
        raw_text = m.group(2).strip()

        # 顺序很关键：先去脚本噪声标签，再渲染 wikitext 模板与清洗 [[内链|文字]]（先于去残余脚本标签，
        # 否则 [[阿米娅|阿米娅]] 会被 [..] 正则误删），最后清残余字母开头的脚本标签和括号动作——
        # 既不会把 {{DrName}} 删掉丢主语，也不会让 [Character(name="avg_x")] 的英文括号混进神态。
        text = SCRIPT_NOISE_RE.sub("", raw_text)
        text = _clean_story_wikitext(text)
        text = re.sub(r"\[/?[A-Za-z][^\]\n]*\]", "", text)
        narrations = NARRATION_RE.findall(text)
        text = NARRATION_RE.sub("", text).strip()
        lines = [line.strip() for line in text.split("\n") if line.strip() and line.strip() not in ("{{", "}}")]
        text = "\n".join(lines)

        scene_key, current_scene = _scene_at(m.start())

        # PRTS 中 [name=""] 或 [name="旁白"] 表示无说话人的旁白文本，归入同场景下一条台词的 narration
        if not raw_speaker or raw_speaker in ("旁白", "???旁白"):
            if text:
                pending_by_scene.setdefault(scene_key, []).append(text)
            continue

        if not text:
            continue

        # 归一化说话人名：PRTS 剧情里同一角色常带括号注释（特蕾西娅(幼年)）或
        # 用别名（魔王），不归一化会把目标角色的台词判成他人台词而整条丢弃。
        speaker = normalize_speaker_name(raw_speaker, character)

        merged_narration = pending_by_scene.pop(scene_key, []) + narrations

        results.append(
            {
                "speaker": speaker,
                "text": text,
                "narration": merged_narration,
                "scene": current_scene,
                "is_target": speaker == character,
                "reply_to": None,
            }
        )

    return results


def _extract_wikitext_dialogues(wikitext: str, character: str) -> list[dict]:
    """
    从 wikitext 对话格式中提取对话（旧版格式）

    格式: '''角色名'''：台词
    """
    results = []
    current_scene = "未标注场景"

    for line in wikitext.split("\n"):
        line_stripped = line.strip()

        # 检测场景标题
        scene_match = SCENE_HEADER_RE.match(line_stripped)
        if scene_match:
            current_scene = scene_match.group(1).strip()
            # 跳过空标题或仅含等号/空白的标题
            if not current_scene or re.match(r"^[=\s]+$", current_scene):
                continue
            continue

        # 检测对话行
        diag_match = WIKITEXT_DIALOGUE_RE.match(line_stripped)
        if diag_match:
            speaker = diag_match.group(1).strip()
            text = diag_match.group(2).strip()

            # 先清洗 wikitext（含内链/模板）再提取括号内动作描写，
            # 避免 [[恢复药剂(中)]] 这类链接名里的括号被误当成角色神态旁白
            cleaned_wiki = _clean_story_wikitext(text)
            narrations = NARRATION_RE.findall(cleaned_wiki)
            clean_text = NARRATION_RE.sub("", cleaned_wiki).strip()

            # 过滤空文本与空说话人
            if not clean_text or not speaker:
                continue

            # 归一化说话人名（括号注释 / 别名），与脚本格式保持同一口径
            speaker = normalize_speaker_name(speaker, character)

            results.append(
                {
                    "speaker": speaker,
                    "text": clean_text,
                    "narration": narrations,
                    "scene": current_scene,
                    "is_target": speaker == character,
                    "reply_to": None,
                }
            )

    return results


# ──────────────────────────────────────────────
# 场景与时期推断
# ──────────────────────────────────────────────


def detect_situation_type(scene: str, text: str, narration: list | str | None) -> str:
    """基于关键词推断场景类型（与 SITUATION_KEYWORDS + casual 标签体系统一）"""
    if isinstance(narration, list):
        narr_text = " ".join(str(n) for n in narration if n is not None)
    elif isinstance(narration, str):
        narr_text = "" if narration.strip() in ("", "[]") else narration
    else:
        narr_text = ""
    combined = f"{scene or ''} {text or ''} {narr_text}"

    # 按优先级检查（confront 最特殊，优先匹配）
    for sit_type, keywords in SITUATION_KEYWORDS.items():
        if any(kw in combined for kw in keywords):
            matched_sit: str = sit_type
            return matched_sit

    return "casual"


# ──────────────────────────────────────────────
# 对话归属精确化（升级新增）
# ──────────────────────────────────────────────

# 非目标说话人的通用语言/称呼映射（不含特定角色的跨时期代号：
# 「魔王 → 特蕾西娅」「维什戴尔 → W」只属于目标别名组，在 target_character 匹配时由第 2 步归一；
# 若蒸馏其他角色时把剧情中的维什戴尔硬改成 W、把「魔王」硬改成特蕾西娅，会造成非目标角色串名污染）。
_SPEAKER_ALIAS_MAP = {
    "特雷西斯": "特雷西斯",
    "博士": "博士",
    "Doctor": "博士",
    "凯尔希": "凯尔希",
    "阿米娅": "阿米娅",
    "W": "W",
}


# 等价代号/别名组（双向归一到目标角色：例如 target=魔王 时「特蕾西娅」也归一到「魔王」，反之亦然）
_SPEAKER_ALIAS_GROUPS: list[frozenset[str]] = [
    frozenset({"特蕾西娅", "魔王"}),
    frozenset({"W", "维什戴尔"}),
    frozenset({"博士", "Doctor"}),
]


def normalize_speaker_name(raw_name: str, target_character: str = "") -> str:
    """标准化说话者名称

    处理：
    - 括号注释：特蕾西娅(幼年) → 特蕾西娅
    - 双向别名组归一到目标角色（目标为「魔王」时「特蕾西娅」归一到「魔王」，不单向硬改本名）
    - 合并多余空白但保留英文名内部单词间空格（如 "Knight Knight" 不变 "KnightKnight"）

    Args:
        raw_name: 原始说话者名称
        target_character: 目标角色名（用于判断别名是否指向目标）

    Returns:
        标准化后的名称
    """
    # 去除成对括号注释，并清理可能残留的孤立括号
    clean = re.sub(r"[（(][^（）()]*[）)]", "", str(raw_name or ""))
    clean = clean.strip(" \t\r\n（）()")

    # 合并连续空白为单个空格，保留英文说话人内部空格
    clean = re.sub(r"\s+", " ", clean).strip()
    target = re.sub(r"\s+", " ", str(target_character or "")).strip()

    if not clean:
        return clean

    # 1. 目标本名精确优先：「魔王」作为目标角色时不能被改写成「特蕾西娅」，
    #    「维什戴尔」作为目标角色时也不能被改写成「W」。
    if target and clean == target:
        return target

    # 2. 属于目标角色的别名/同组代号：双向归一到 target_character
    if target:
        for group in _SPEAKER_ALIAS_GROUPS:
            if target in group and clean in group:
                return target
        if _SPEAKER_ALIAS_MAP.get(clean) == target:
            return target

    # 3. 非目标说话人的通用别名（如 Doctor → 博士）
    if clean in _SPEAKER_ALIAS_MAP:
        return _SPEAKER_ALIAS_MAP[clean]

    return clean


# ──────────────────────────────────────────────
# 情感标注（升级新增）
# ──────────────────────────────────────────────

# 舞台指示中的情感关键词
_EMOTION_STAGE_KEYWORDS = {
    "温柔": ["柔和", "微笑", "温暖", "轻声", "温柔", "柔声"],
    "悲伤": ["沉默", "低头", "叹息", "泪水", "悲伤", "哀伤", "哽咽"],
    "愤怒": ["愤怒", "厉声", "冷声", "目光锐利", "怒视", "咬牙"],
    "坚定": ["坚定", "直视", "平静", "沉稳", "决然"],
    "惊讶": ["惊讶", "震惊", "愣住", "意外"],
    "嘲讽": ["冷笑", "嗤笑", "嘲讽", "讥讽", "轻蔑"],
    "克制": ["克制", "压抑", "沉默片刻", "停顿"],
}


def extract_emotion_from_stage_direction(narration: list[str]) -> str | None:
    """从舞台指示中提取情感标注

    如：narration = ["目光柔和"] → emotion = "温柔"
        narration = ["沉默", "低头"] → emotion = "悲伤"

    Args:
        narration: 括号内的舞台指示列表

    Returns:
        情感标签，或 None（无法判断）
    """
    if not narration:
        return None

    combined = " ".join(narration)

    # 统计各情感类别的匹配数
    emotion_scores: dict[str, int] = {}
    for emotion, keywords in _EMOTION_STAGE_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in combined)
        if score > 0:
            emotion_scores[emotion] = score

    if not emotion_scores:
        return None

    # 返回得分最高的情感
    return max(emotion_scores, key=cast(Callable[[str], int], emotion_scores.get))


# 章节级时期推断缓存：同一章节的 N 条台词只推断 1 次
# 键 = 章节名；值 = 章节级时期（空字符串表示「无章节级信息，交由行级场景判断」）
_CHAPTER_PHASE_CACHE: dict[str, str] = {}


def _infer_chapter_level_phase(chapter: str) -> str:
    """章节级时期推断（与 scene 无关，结果可安全缓存）

    推断优先级：
    1. 章节代码映射（CHAPTER_PHASE_MAP）—— 命中即返回（可能显式返回 "unknown"）
    2. 活动名映射（ACTIVITY_PHASE_MAP）
    3. phase_inferrer 活动元数据（可能触网，因此必须按章节缓存）

    Returns:
        时期 id；空字符串表示「本章节没有可用的章节级信息」
    """
    mapped: str | None = chapter_code_to_phase(chapter)
    if mapped and mapped != "unknown":
        return mapped

    for activity, phase in ACTIVITY_PHASE_MAP.items():
        if activity in chapter:
            activity_phase: str = phase
            return activity_phase

    if HAS_PHASE_INFERRER and not _prts_is_offline():
        result = infer_phase_from_activity_meta(chapter)
        if result and result.phase != "unknown":
            inferred_phase: str = result.phase
            return inferred_phase

    return ""


def infer_phase(scene: str, chapter: str) -> str:
    """基于章节名和场景关键词推断时间阶段

    推断优先级：
    1. 章节级推断（代码映射 / 活动名 / 活动元数据），结果按章节缓存
    2. 场景关键词匹配（行级、纯本地，零网络）

    性能说明：原实现逐条台词调用本函数，未命中章节映射时每条都会触发
    一次 PRTS 元数据请求（O(台词数) 次 HTTP）。现在章节级结果只计算一次。
    """
    if chapter not in _CHAPTER_PHASE_CACHE:
        _CHAPTER_PHASE_CACHE[chapter] = _infer_chapter_level_phase(chapter)

    chapter_phase = _CHAPTER_PHASE_CACHE.get(chapter, "")
    if chapter_phase and chapter_phase != "unknown":
        return chapter_phase

    # 退而用场景关键词（使用更精确的词组减少误判）
    scene_lower = scene.lower()
    if any(kw in scene_lower for kw in ["巴别塔", "内战", "卡兹戴尔"]):
        return "babel"
    if any(kw in scene_lower for kw in ["复活", "黑冠", "赦罪师"]):
        return "resurrected"
    # "魔王" 需结合卡兹戴尔语境才判定为 babel
    if "魔王" in scene_lower and "卡兹戴尔" in scene_lower:
        return "babel"

    return "unknown"


def _natural_title_key(title: str) -> list:
    """自然排序键：让 'BB-2' 排在 'BB-10' 前，'/BEG' 排在 '/END' 前（下标奇偶类型恒定可比较）"""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", title.lower())]


def discover_story_pages(activity_name: str) -> list[str]:
    """自动发现活动的剧情子页面（/BEG、/END、/NBT 等后缀），按剧情自然顺序排序

    - 支持传关卡前缀/代号（如 ``DM-``、``DM``、``BB-``）或活动中文名（如 ``生于黑夜``）：
      传中文活动名时先从活动主页 wikitext 提取关卡代号前缀（如 ``DM-``），再做 prefixsearch，
      避免拿「生于黑夜/BEG」这种不存在的页面名去搜而空手而归。
    - 支持 ``prefixsearch`` 的 ``continue`` 分页（最多 2 页，总量受控）。
    """
    from prts_client import prts_api_get

    activity_name = (activity_name or "").strip()
    if _prts_is_offline() or not activity_name:
        return []

    prefixes: list[str] = [activity_name]
    code_match = re.match(r"^([A-Za-z]{1,4}-?)", activity_name)
    if code_match and code_match.group(1) not in prefixes:
        prefixes.insert(0, code_match.group(1))

    # 若传入的是中文活动名（无拉丁代号），从活动主页提取出现的关卡代号前缀（如 DM-）
    if not re.search(r"[A-Za-z]", activity_name) and not _prts_is_offline():
        act_wt: str = fetch_page_wikitext(activity_name, follow_redirects=True)
        if act_wt:
            code_prefixes = re.findall(r"(?<![A-Za-z0-9])([A-Z]{2,3}-(?=\d))", act_wt)
            for cp in code_prefixes:
                if cp not in prefixes:
                    prefixes.append(cp)

    found: list[str] = []

    def _add_title(t: str) -> None:
        if t and _STORY_SUBPAGE_SUFFIX_RE.search(t) and t not in found:
            found.append(t)

    # 控制总 API 请求数：对每个前缀最多取 2 页（pscontinue）
    for pref in prefixes[:4]:
        pscontinue = ""
        for _page_num in range(2):
            params = {
                "action": "query",
                "list": "prefixsearch",
                "pssearch": pref,
                "pslimit": "200",
            }
            if pscontinue:
                params["pscontinue"] = pscontinue
            data = prts_api_get(params)
            query = data.get("query") if isinstance(data, dict) else None
            raw_results = query.get("prefixsearch", []) if isinstance(query, dict) else []
            for r in raw_results if isinstance(raw_results, list) else []:
                if isinstance(r, dict) and isinstance(r.get("title"), str):
                    _add_title(r["title"])
            cont = data.get("continue") if isinstance(data, dict) else None
            pscontinue = str(cont.get("pscontinue") or "") if isinstance(cont, dict) else ""
            if not pscontinue or not raw_results:
                break

    # 若从关卡前缀提取还不足且活动主页含显式 /BEG、/END、/NBT 内链，补收一次内链中的子页名
    if not re.search(r"[A-Za-z]", activity_name):
        act_wt_cached: str = fetch_page_wikitext(activity_name, follow_redirects=True)
        if act_wt_cached:
            for m_link in re.finditer(r"\[\[([^\]|]+?)(?:\|[^\]]*)?\]\]", act_wt_cached):
                cand = m_link.group(1).strip()
                _add_title(cand)

    return sorted(found, key=_natural_title_key)


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def main():
    import cli

    parser = argparse.ArgumentParser(description="PRTS 剧情对话提取器")
    parser.add_argument(
        "--chapter", action="append", help="章节/剧情页面名（可多次指定），如 'DM-1 埋藏/BEG' 或 '7-10 暗淡者之火/BEG'"
    )
    parser.add_argument("--discover", help="自动发现活动的剧情子页面（传入活动名或章节前缀，如 'DM'、'生于黑夜'）")
    parser.add_argument("--character", required=True, help="角色名")
    parser.add_argument("--output", help="输出文件路径（默认 stdout）")
    args = parser.parse_args()

    character = args.character.strip()
    if not character:
        parser.error("--character 不能为空或纯空白")

    # 确定要提取的章节列表（去空白并保序去重，避免同一页重复抓取产生重复台词）
    raw_chapters: list[str] = [c.strip() for c in (args.chapter or []) if c and c.strip()]
    chapters: list[str] = list(dict.fromkeys(raw_chapters))
    if args.discover:
        if _prts_is_offline():
            err_payload = {
                "success": False,
                "error": "当前处于离线模式（ARKNIGHTS_OFFLINE=1），无法在线执行 --discover 自动发现",
                "chapters": chapters,
            }
            cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            cli.finish(err_payload)
        discovered = discover_story_pages(args.discover)
        if discovered:
            logger.info("发现 %d 个剧情页面: %s", len(discovered), ", ".join(discovered[:5]))
            if len(discovered) > 5:
                logger.info("  ... 及其他 %d 个页面", len(discovered) - 5)
            for page in discovered:
                if page not in chapters:
                    chapters.append(page)
        else:
            logger.warning("未发现 '%s' 的剧情子页面", args.discover)

    if not chapters:
        if args.discover:
            err_payload = {"success": False, "error": f"未发现 '{args.discover}' 的可提取剧情子页面", "chapters": []}
            cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
            cli.finish(err_payload)
        parser.error("请指定 --chapter 或 --discover 参数")

    all_dialogues: list[dict] = []
    fetched_pages: list[str] = []
    failed_pages: list[str] = []

    for chapter in chapters:
        wikitext = fetch_chapter_wikitext(chapter)
        if not wikitext:
            failed_pages.append(chapter)
            continue
        fetched_pages.append(chapter)

        dialogues = extract_dialogues(wikitext, character)

        # 标注场景类型和时期
        for d in dialogues:
            d["situation_type"] = detect_situation_type(d["scene"], d["text"], d.get("narration", []))
            d["phase"] = infer_phase(d["scene"], chapter)

        # 统计
        target_count = sum(1 for d in dialogues if d["is_target"])
        all_dialogues.extend(dialogues)

        logger.info("章节 '%s': %d 目标台词 / %d 总台词", chapter, target_count, len(dialogues))

    # 全部页面都没拉到（网络故障/页面全不存在）属于运行期失败，不能写空 JSON 报 success
    if not fetched_pages:
        cli.safe_print(
            f"错误：所有指定页面均未能获取（{len(failed_pages)} 个失败）",
            file=sys.stderr,
        )
        err_payload = {
            "success": False,
            "error": "所有章节页面均获取失败或内容为空",
            "failed_pages": failed_pages,
            "chapters": chapters,
        }
        cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        cli.finish(err_payload)

    # 统计各时期分布
    phase_dist: dict[str, int] = {}
    for d in all_dialogues:
        if d["is_target"]:
            phase = d.get("phase", "unknown")
            phase_dist[phase] = phase_dist.get(phase, 0) + 1

    target_total = sum(1 for d in all_dialogues if d["is_target"])
    if target_total == 0:
        logger.warning("成功拉取 %d 个页面，但未找到角色 '%s' 的目标台词", len(fetched_pages), character)

    if not all_dialogues:
        err_payload = {
            "success": False,
            "error": "页面已拉取，但未提取到任何剧情对话（页面可能非剧情页或角色名有误）",
            "fetched_pages": fetched_pages,
            "failed_pages": failed_pages,
        }
        cli.safe_print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        cli.finish(err_payload)

    result = {
        "character": character,
        "chapters": chapters,
        "fetched_pages": fetched_pages,
        "failed_pages": failed_pages,
        "total_target_lines": target_total,
        "total_context_lines": len(all_dialogues),
        "phase_distribution": phase_dist,
        "dialogues": all_dialogues,
    }
    if target_total == 0:
        result["warning"] = f"未匹配到角色 '{character}' 的目标台词，dialogues 中仅含其他角色上下文台词"

    output_json = json.dumps(result, ensure_ascii=False, indent=2)

    if args.output:
        atomic_write_text(args.output, output_json)
        summary = {
            "success": True,
            "output": args.output,
            "target_lines": result["total_target_lines"],
            "fetched_pages": len(fetched_pages),
            "failed_pages": failed_pages,
        }
        if target_total == 0:
            summary["warning"] = result["warning"]
        cli.safe_print(json.dumps(summary, ensure_ascii=False))
    else:
        cli.safe_print(output_json)


if __name__ == "__main__":
    main()
