#!/usr/bin/env python3
"""
游戏资料解析器 —— 从 PRTS Wiki 等来源提取角色信息

用法:
    # 从 PRTS Wiki 直接获取并解析角色信息
    python game_data_parser.py --source prts --name 阿米娅
    python game_data_parser.py --source prts --name 魔王

    # 解析本地 Markdown/Wikitext 文件
    python game_data_parser.py --source local --file ./raw_data/theresa.md

    # 仅生成 slug
    python game_data_parser.py --slug-only --name 特蕾西娅

输出:
    JSON 格式的结构化角色数据，写入 stdout 或 --output 指定文件
"""

import argparse
import hashlib
import html
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, TypedDict, cast
from urllib.parse import quote

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import assets
import cli
from _pinyin_chars import CHAR_PINYIN, EXTRA_WORD_PINYIN
from constants import SLUG_RE
from prts_client import fetch_page_wikitext as _prts_fetch_wikitext
from prts_client import is_offline as _prts_is_offline
from prts_client import prts_api_get
from shared_utils import atomic_write_text, load_json_safe, read_text_utf8, setup_logging, validate_slug

logger = setup_logging("game_data_parser")


class _OperatorDataRequired(TypedDict):
    """角色数据 — 必填字段（核心标识，缺失则无法定位角色）"""

    name_zh: str
    slug: str
    source_url: str


class OperatorData(_OperatorDataRequired, total=False):
    """角色数据 — 可选字段（从 PRTS 解析，可能因页面格式而缺失）

    必填字段继承自 _OperatorDataRequired:
        name_zh: 角色中文名
        slug: URL 安全标识符
        source_url: PRTS 页面 URL

    以下为可选字段:
    """

    name_en: str
    race: str
    faction: str
    identity: str
    mbti: str
    personality_type: str
    core_traits: list[str]
    speech_style: str
    archives: list[dict[str, Any]]
    voice_lines: list[dict[str, Any]]
    tags: list[str]
    page_type: str


# ──────────────────────────────────────────────
# 数据模型
# ──────────────────────────────────────────────

OPERATOR_SCHEMA = {
    "name_zh": "",
    "name_en": "",
    "slug": "",
    "race": "",
    "faction": "",
    "identity": "",
    "mbti": "",
    "personality_type": "",
    "core_traits": [],
    "leadership_style": "",
    "impression": "",
    "timeline": [],
    "relationships": [],
    "abilities": [],
    "weaknesses": [],
    "signature_lines": [],
    "visual_traits": [],
    "misconceptions": [],
    "source_url": "",
    "last_updated": "",
}


# ──────────────────────────────────────────────
# PRTS API 请求（委托给 prts_client）
# ──────────────────────────────────────────────


def _get_page_wikitext(title: str) -> str | None:
    """通过 prts_client 获取页面 wikitext 内容

    区分「页面不存在」与「网络失败」的耗时行为：页面不存在（missing 标记）立即返回 None，
    不再用不带 redirects 的请求反复查询；离线模式下直接短路不触网。

    Args:
        title: 页面标题（如 "阿米娅"、"魔王"）

    Returns:
        Wikitext 字符串，页面不存在或获取失败时返回 None
    """
    title = (title or "").strip()
    if not title or _prts_is_offline():
        return None

    # 优先使用 prts_client 的 parse API（自动跟随 redirect，prts_api_get 内部已有重试）
    wikitext: str = _prts_fetch_wikitext(title, follow_redirects=True)
    if wikitext:
        return wikitext

    # fallback: 通过 revisions API 检查页面是否存在（跟随 redirect，兼容两种 formatversion）
    data = prts_api_get(
        {
            "action": "query",
            "titles": title,
            "prop": "revisions",
            "rvprop": "content",
            "rvlimit": "1",
            "redirects": "1",
        }
    )
    if not data:
        return None
    query = data.get("query")
    raw_pages = query.get("pages", {}) if isinstance(query, dict) else {}
    pages_iter: list[object] = (
        list(raw_pages.values())
        if isinstance(raw_pages, dict)
        else (list(raw_pages) if isinstance(raw_pages, list) else [])
    )
    for page_obj in pages_iter:
        if not isinstance(page_obj, dict):
            continue
        if "missing" in page_obj or "invalid" in page_obj:
            return None
        revisions = page_obj.get("revisions", [])
        if isinstance(revisions, list) and revisions and isinstance(revisions[0], dict):
            rev = revisions[0]
            content = rev.get("*")
            if not isinstance(content, str):
                slots = rev.get("slots")
                main = slots.get("main") if isinstance(slots, dict) else None
                if isinstance(main, dict):
                    content = main.get("*") or main.get("content")
            return content if isinstance(content, str) else None
    return None


# ──────────────────────────────────────────────
# 文本清洗
# ──────────────────────────────────────────────


def _extract_template_body(wikitext: str, template_name: str) -> str | None:
    """从 wikitext 中提取指定模板的主体内容，正确处理嵌套 {{}}

    与简单的正则不同，此函数通过计数大括号深度来匹配模板边界，
    因此模板内部包含 {{color|...}} 等嵌套模板时不会提前截断。

    Args:
        wikitext: 完整的 wikitext 文本
        template_name: 模板名（如 "CharinfoV2"、"人员档案" 等）

    Returns:
        模板主体文本（含 | 字段行），未找到时返回 None
    """
    # 先剔除 HTML 注释（避免把被注释掉的模板当作有效模板解析）
    text = re.sub(r"<!--.*?-->", "", wikitext, flags=re.DOTALL)

    # 构建模板开始标记的转义正则（允许 {{ 与模板名间有空格，模板名后须为 |、空白或 }}，防误配 CharinfoV20）
    escaped_name = re.escape(template_name)
    start_pattern = re.compile(r"\{\{\s*" + escaped_name + r"(?=\s*[|\n}]|$)")
    start_match = start_pattern.search(text)
    if not start_match:
        return None

    # 不消费后面的分隔符：body 原样保留首字符 `|` 或换行，统一由字段切分器处理
    pos = start_match.end()
    depth = 1
    body_start = pos
    max_depth = 50

    while pos < len(text) and depth > 0:
        next_open = text.find("{{", pos)
        next_close = text.find("}}", pos)

        if next_close == -1:
            return None

        if next_open != -1 and next_open < next_close:
            depth += 1
            if depth > max_depth:
                logger.warning("模板嵌套深度超过 %d，可能为异常数据", max_depth)
                return None
            pos = next_open + 2
        else:
            depth -= 1
            pos = next_close + 2
            if depth == 0:
                return text[body_start:next_close]

    # 未找到完整闭合：返回 None，不把越界的半截模板字段混进解析结果
    return None


def _find_template_close(text: str, open_idx: int) -> int:
    """返回与 ``open_idx`` 处 ``{{`` 配对的 ``}}`` 之后的位置；未闭合返回 -1。

    用深度计数而非非贪婪正则：游戏文本里 ``{{DrName|前缀=Dr.}}`` 这类
    模板会嵌在 ``{{VoiceData/word|中文|...}}`` 内部，非贪婪匹配会在内层
    的 ``}}`` 处提前收尾，把整句台词截成模板片段。
    """
    depth = 0
    i = open_idx
    n = len(text)
    while i < n:
        if text.startswith("{{", i):
            depth += 1
            i += 2
        elif text.startswith("}}", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return -1


def _split_template_args(body: str) -> list[str]:
    """按顶层 ``|`` 切分模板参数，忽略嵌套模板 ``{{}}`` 和内链 ``[[]]`` 内部的 ``|``"""
    args: list[str] = []
    cur: list[str] = []
    depth = 0
    link_depth = 0
    i = 0
    n = len(body)
    while i < n:
        if body.startswith("{{", i):
            depth += 1
            cur.append("{{")
            i += 2
            continue
        if body.startswith("}}", i):
            if depth > 0:
                depth -= 1
            cur.append("}}")
            i += 2
            continue
        if body.startswith("[[", i):
            link_depth += 1
            cur.append("[[")
            i += 2
            continue
        if body.startswith("]]", i):
            if link_depth > 0:
                link_depth -= 1
            cur.append("]]")
            i += 2
            continue
        ch = body[i]
        if ch == "|" and depth == 0 and link_depth == 0:
            args.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    args.append("".join(cur))
    return args


def _parse_template_kv(body: str) -> dict[str, str]:
    """把模板主体解析为顶层 ``key=value`` 字典（支持单行多字段、任意字段顺序，忽略无 ``=`` 的裸参数）"""
    s = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()
    if s.startswith("{{"):
        m = re.match(r"^\{\{\s*[^{}|\s]+\s*", s)
        if m:
            s = s[m.end() :]
    s = s.lstrip()
    if s.startswith("|"):
        s = s[1:]
    kv: dict[str, str] = {}
    for part in _split_template_args(s):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip()
        value = value.strip()
        if key and not key.startswith("{") and "\n" not in key:
            kv[key] = value
    return kv


_DRNAME_DEFAULT = "博士"


def _template_to_text(name: str, args: list[str]) -> str:
    """把单个模板转换成可读文本。

    - ``{{!}}`` → 字面竖线 ``|``
    - ``{{DrName|前缀=Dr.|后缀=}}`` → 拼接前后缀（默认「博士」）
    - 其它模板 → 取最后一个不含 ``=`` 的参数作为显示文本，否则丢弃
    """
    if name.strip() == "!":
        return "|"
    if name.strip() in ("DrName", "PlayerName"):
        values: dict[str, str] = {}
        for arg in args:
            key, _, value = arg.partition("=")
            if value:
                values[key.strip()] = value.strip()
        rendered = f"{values.get('前缀', '')}{values.get('后缀', '')}"
        # 中文台词里出现纯拉丁称呼（如 "Dr."）是模板变量，统一还原为「博士」
        if not rendered or re.fullmatch(r"[A-Za-z.\s]+", rendered):
            return _DRNAME_DEFAULT
        return rendered
    for arg in reversed(args):
        stripped = arg.strip()
        if stripped and "=" not in stripped:
            return stripped
    return ""


def _render_templates(text: str) -> str:
    """逐个展开/移除模板调用（支持嵌套），保留可见文本。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("{{", i):
            end = _find_template_close(text, i)
            if end == -1:
                out.append(text[i:])
                break
            body = text[i + 2 : end - 2]
            parts = _split_template_args(body)
            rendered = _template_to_text(parts[0], parts[1:])
            out.append(_render_templates(rendered) if "{{" in rendered else rendered)
            i = end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def clean_wikitext(raw: str) -> str:
    """移除 MediaWiki 标记，保留纯文本"""
    text = raw if isinstance(raw, str) else ("" if raw is None else str(raw))

    # 移除 HTML 注释
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)

    # 移除 <ref>...</ref>
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.DOTALL)

    # 展开/移除模板调用（支持嵌套；DrName 等变量还原为可读文本）
    text = _render_templates(text)

    # 换行标签先转为换行（必须在去 HTML 标签之前做，否则两段话会挤在一起）
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)

    # 移除 Wiki 链接标记 [[...|显示文本]] → 显示文本（由内向外多轮展开，支持嵌套链接）
    def _replace_link(match: re.Match[str]) -> str:
        inner = match.group(1)
        _target, sep, disp = inner.partition("|")
        return disp if sep else inner

    for _ in range(4):
        new_text = re.sub(r"\[\[([^[\]]*)\]\]", _replace_link, text)
        if new_text == text:
            break
        text = new_text

    # 移除加粗/斜体标记
    text = re.sub(r"'{2,5}", "", text)

    # 移除 HTML 标签（要求 < 后紧跟可选 / 与 ASCII 字母标签名，避免把正文「攻击力 < 3000 且防御 > 100」整段误删）
    text = re.sub(r"</?\s*[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?>", "", text)

    # 还原 HTML 实体（&nbsp; / &amp; 等）并清理多余空白
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = text.strip()

    return text


_VOICE_LANG_LABELS = ("中文", "日文", "日文1", "英文", "英语", "韩文", "韩语", "粤语", "方言")


def _extract_voice_block_lang_text(parts: list[str]) -> tuple[str, str]:
    """从 ``VoiceData/word`` 模板的参数列表（不含模板名）解析 ``(语种标签, 文本)``"""
    named: dict[str, str] = {}
    positional: list[str] = []
    for arg in parts:
        key, sep, val = arg.partition("=")
        # 仅白名单键视为命名参数，避免把台词里天然的 "=" 误判成 key=value
        if sep and key.strip() in ("lang", "语种", "text", "文本", *_VOICE_LANG_LABELS[:7]):
            named[key.strip()] = val.strip()
        else:
            positional.append(arg.strip())

    block_lang = str(named.get("lang") or named.get("语种") or "").strip()
    block_text = str(named.get("text") or named.get("文本") or "").strip()

    if not positional and not block_text:
        for lbl in _VOICE_LANG_LABELS:
            if lbl in named and named[lbl]:
                return lbl, named[lbl]
        return block_lang, block_text

    if positional and positional[0] in _VOICE_LANG_LABELS:
        if not block_lang:
            block_lang = positional[0]
        if len(positional) >= 2 and not block_text:
            block_text = "|".join(positional[1:])
    elif positional and not block_text:
        block_text = "|".join(positional)
    return block_lang, block_text


def _clean_voice_line(raw: str, lang: str = "zh") -> str:
    """从语音台词中提取指定语言文本，移除 VoiceData 模板标记

    真实语音页 ``|台词1=`` 常把 ``中文 / 日文 / 英文`` 多个 ``{{VoiceData/word}}`` 首尾相连写在同一行；
    本函数逐个按括号配对扫描所有块，优先挑选目标语言块（zh→中文，en→英文/英语），找不到时回退首块。
    """
    raw = (raw or "").strip()
    target_labels = ("中文",) if lang.lower().startswith("zh") else ("英文", "英语")

    blocks: list[tuple[str, str]] = []
    pos = 0
    pattern = re.compile(r"\{\{\s*VoiceData/word(?=\s*[|}])")
    while True:
        m = pattern.search(raw, pos)
        if not m:
            break
        end = _find_template_close(raw, m.start())
        if end == -1:
            break
        parts = _split_template_args(raw[m.start() + 2 : end - 2])
        block_lang, block_text = _extract_voice_block_lang_text(parts[1:])
        if block_text:
            blocks.append((block_lang, block_text))
        pos = end

    for blk_lang, blk_text in blocks:
        if blk_lang in target_labels and blk_text.strip():
            return clean_wikitext(blk_text).strip()
    if blocks and blocks[0][1].strip():
        return clean_wikitext(blocks[0][1]).strip()
    # fallback：直接清洗
    return clean_wikitext(raw)


# ──────────────────────────────────────────────
# PRTS Wiki 解析 — 元数据
# ──────────────────────────────────────────────


def parse_prts_operator_name(name: str) -> dict[str, str]:
    """
    从 PRTS Wiki 角色名构造 URL 和 slug

    PRTS URL 格式: https://prts.wiki/w/{角色名}
    """
    slug = to_slug(name)
    url = f"https://prts.wiki/w/{quote(name)}"
    return {"slug": slug, "source_url": url}


# ──────────────────────────────────────────────
# PRTS Wiki 解析 — 干员信息
# ──────────────────────────────────────────────


def _extract_kv_mapped_fields(
    wikitext: str, template_names: tuple[str, ...], field_map: dict[str, str]
) -> dict[str, Any]:
    """按候选模板名顺序提取首个可用模板的键值字段，统一经 ``clean_wikitext`` 清洗"""
    info: dict[str, Any] = {}
    for tpl in template_names:
        body = _extract_template_body(wikitext, tpl)
        if not body:
            continue
        kv = _parse_template_kv(body)
        if not kv:
            continue
        for zh_key, en_key in field_map.items():
            raw_val = kv.get(zh_key)
            if raw_val is None:
                continue
            value = clean_wikitext(raw_val).strip()
            if value and value != "未公开" and en_key not in info:
                info[en_key] = value
        return info
    return info


def _extract_charinfo(wikitext: str) -> dict[str, Any]:
    """从干员页面的 CharinfoV2 或 Charinfo 模板中提取基本信息（支持单行多字段与字段乱序）"""
    field_map = {
        "干员名": "name_zh",
        "干员外文名": "name_en",
        "稀有度": "rarity",
        "职业": "profession",
        "分支": "branch",
        "所属国家": "country",
        "所属组织": "faction",
        "位置": "position",
        "标签": "tags",
        "画师": "artist",
        "中文配音": "cv_zh",
    }
    return _extract_kv_mapped_fields(wikitext, ("CharinfoV2", "Charinfo"), field_map)


def _extract_enemy_info(wikitext: str) -> dict[str, Any]:
    """从敌人/NPC 页面的 {{敌人信息/xxx}} 模板中提取基本信息（适用于特蕾西娅等非干员角色）"""
    info: dict[str, Any] = {}
    template_name_match = re.search(r"\{\{\s*敌人信息/([A-Za-z0-9_-]+)(?=\s*[|\n}])", wikitext)
    if not template_name_match:
        return info

    full_template_name = f"敌人信息/{template_name_match.group(1)}"
    fields = _extract_template_body(wikitext, full_template_name)
    if not fields:
        return info

    kv = _parse_template_kv(fields)
    field_map = {
        "名称": "name_zh",
        "地位级别": "threat_level",
        "描述": "description",
        "伤害类型": "damage_type",
        "攻击方式": "attack_type",
        "种类": "race",
    }
    for zh_key, en_key in field_map.items():
        raw_val = kv.get(zh_key)
        if raw_val is not None:
            value = clean_wikitext(raw_val).strip()
            if value:
                info[en_key] = value

    raw_ability = kv.get("能力", "").strip()
    if raw_ability:
        ability_text = clean_wikitext(raw_ability).strip()
        if ability_text:
            info["abilities_raw"] = ability_text

    return info


def _extract_archives(wikitext: str) -> list[dict[str, Any]]:
    """从干员档案模板中提取档案文本（兼容字段乱序、条件行位置变化、单行模板与嵌套标记）"""
    archives: list[dict[str, Any]] = []

    fields = _extract_template_body(wikitext, "人员档案")
    if fields is None:
        # fallback：尝试旧格式 ==干员档案== 区域（支持文件末尾闭合、不硬截断 [:500]）
        archive_section = re.search(
            r"={2,}\s*干员档案\s*={2,}[ \t]*\r?\n(.*?)(?=\r?\n={2,}[^=]|\Z)",
            wikitext,
            re.DOTALL,
        )
        if archive_section:
            text = clean_wikitext(archive_section.group(1)).strip()
            if text:
                archives.append({"index": 0, "title": "干员档案", "text": text})
        return archives

    kv = _parse_template_kv(fields)
    archive_keys: set[int] = set()
    for key in kv:
        km = re.fullmatch(r"档案(\d+)", key)
        if km:
            archive_keys.add(int(km.group(1)))

    matched_indices: set[int] = set()
    for idx in sorted(archive_keys):
        title = clean_wikitext(kv.get(f"档案{idx}", "")).strip()
        raw_text = kv.get(f"档案{idx}文本") or kv.get(f"档案{idx}内容") or ""
        text = clean_wikitext(raw_text).strip()
        if text:
            archives.append({"index": idx, "title": title, "text": text})
            matched_indices.add(idx)

    missed = archive_keys - matched_indices
    if missed:
        logger.warning(
            "档案格式可能已变动：以下档案编号存在于模板中但未提取到正文：%s。请检查 PRTS Wiki 模板格式是否发生变化。",
            sorted(missed),
        )

    return archives


def _extract_voice_lines(wikitext: str, lang: str = "zh") -> list[dict[str, str]]:
    """从语音记录模板中提取语音台词

    支持 {{VoiceTable|...}} 包裹或裸字段文本，兼容字段乱序、穿插 |条件N= / |触发类型N= 等行。
    ``lang`` 指定提取目标语种（zh 提取中文，en 提取英文），未找到目标语种时回退首块文本。
    """
    container = _extract_template_body(wikitext, "VoiceTable")
    source_text = container if container is not None else wikitext
    kv = _parse_template_kv(source_text)

    indices: set[int] = set()
    for key in kv:
        km = re.fullmatch(r"标题(\d+)", key)
        if km:
            indices.add(int(km.group(1)))

    lines: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for idx in sorted(indices):
        label = clean_wikitext(kv.get(f"标题{idx}", "")).strip()
        raw_text = kv.get(f"台词{idx}", "").strip()
        text = _clean_voice_line(raw_text, lang=lang) if raw_text else ""
        if not text:
            continue
        key_pair = (label, text)
        if key_pair in seen:
            continue
        seen.add(key_pair)
        lines.append({"label": label, "text": text})

    return lines


def _extract_profile_fields(wikitext: str) -> dict[str, Any]:
    """从 {{人员档案set}} 模板中提取基础档案字段（种族、出身地等）"""
    field_map = {
        "性别": "gender",
        "战斗经验": "combat_experience",
        "出身地": "birthplace",
        "生日": "birthday",
        "种族": "race",
        "身高": "height",
        "矿石病感染情况": "infection_status",
        "是否感染者": "is_infected",
    }
    return _extract_kv_mapped_fields(wikitext, ("人员档案set",), field_map)


def _extract_attribute_fields(wikitext: str) -> dict[str, Any]:
    """从 {{属性}} 模板提取属性信息（所属势力等）"""
    field_map = {
        "所属势力": "faction",
        "隐藏势力": "hidden_faction",
        "所属组织": "faction",
    }
    return _extract_kv_mapped_fields(wikitext, ("属性",), field_map)


# ──────────────────────────────────────────────
# PRTS Wiki 解析 — 主入口
# ──────────────────────────────────────────────


def fetch_and_parse_prts(name: str, lang: str = "zh") -> OperatorData:
    """
    从 PRTS Wiki 获取并解析角色数据

    工作流：
    1. 请求角色主页 wikitext
    2. 自动识别页面类型（干员/敌人/NPC）
    3. 提取基本信息、档案、语音等
    4. 如果是干员且有语音子页面，额外获取语音记录

    Args:
        name: 角色名称（中文）
        lang: 语言偏好（zh / en）

    Returns:
        结构化角色数据 dict；获取失败时返回带 ``success=False`` 与 ``error`` 的 dict
    """
    name = (name or "").strip()
    result: dict[str, Any] = {
        **parse_prts_operator_name(name),
        "name_zh": name,
        "source": "prts",
        "lang": lang,
    }

    if _prts_is_offline():
        result["success"] = False
        result["error"] = "当前处于离线模式（ARKNIGHTS_OFFLINE=1），未请求 PRTS"
        result["suggestion"] = "关闭 ARKNIGHTS_OFFLINE 环境变量，或改用 --source local 本地文件。"
        return cast(OperatorData, result)

    # Step 1: 获取主页面 wikitext（空串也视为失败）
    logger.info("正在从 PRTS Wiki 获取「%s」...", name)
    wikitext = _get_page_wikitext(name)

    if not wikitext:
        result["success"] = False
        result["error"] = f"无法从 PRTS Wiki 获取「{name}」页面内容（页面不存在或网络请求失败）"
        result["suggestion"] = (
            "可能原因：1) 角色名拼写有误；"
            "2) 该角色在 PRTS 上使用不同名称（如特蕾西娅的干员版为「魔王」）；"
            "3) 网络连接异常或触发了请求限流；"
            "4) 该角色尚未有独立页面。若网络不可用可改用 --source local。"
        )
        return cast(OperatorData, result)

    # Step 2: 识别页面类型并提取基本信息
    page_type = _detect_page_type(wikitext)
    result["page_type"] = page_type

    if page_type == "operator":
        charinfo = _extract_charinfo(wikitext)
        result.update(charinfo)

        attrs = _extract_attribute_fields(wikitext)
        if attrs.get("faction") and not result.get("faction"):
            result["faction"] = attrs["faction"]

        profile = _extract_profile_fields(wikitext)
        for key, value in profile.items():
            if key == "race" and value and not result.get("race"):
                result["race"] = value
            elif not result.get(key):
                result[key] = value

        archives = _extract_archives(wikitext)
        result["archives"] = archives

        voice_lines = _extract_voice_lines(wikitext, lang=lang)
        if not voice_lines:
            voice_lines = _fetch_voice_subpage(name, lang=lang)
        result["voice_lines"] = voice_lines

    elif page_type == "enemy":
        enemy_info = _extract_enemy_info(wikitext)
        result.update(enemy_info)

        profile = _extract_profile_fields(wikitext)
        for key, value in profile.items():
            if key == "race" and value and not result.get("race"):
                result["race"] = value
            elif not result.get(key):
                result[key] = value
        result.setdefault("archives", [])
        result.setdefault("voice_lines", [])

    else:
        result["raw_length"] = len(wikitext)
        result["note"] = f"页面类型未识别（{page_type}），已提取基本元数据"

        for pattern, key in [
            (r"\|\s*种族\s*=\s*([^\n|]+)", "race"),
            (r"\|\s*阵营\s*=\s*([^\n|]+)", "faction"),
            (r"\|\s*职业\s*=\s*([^\n|]+)", "profession"),
            (r"\|\s*描述\s*=\s*([^\n|]+)", "description"),
        ]:
            m = re.search(pattern, wikitext)
            if m and not result.get(key):
                result[key] = clean_wikitext(m.group(1)).strip()
        result.setdefault("archives", _extract_archives(wikitext))
        result.setdefault("voice_lines", _extract_voice_lines(wikitext, lang=lang))

    result["success"] = True
    result["fetch_time"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    return cast(OperatorData, result)


def _detect_page_type(wikitext: str) -> str:
    """检测 PRTS 页面类型（支持模板名前后空白、同行紧跟 | 或闭合括号）"""
    if re.search(r"\{\{\s*(?:CharinfoV2|Charinfo)(?=[\s|}])", wikitext):
        return "operator"
    if re.search(r"\{\{\s*敌人信息(?=[\s|}/])", wikitext):
        return "enemy"
    if re.search(r"={2,}\s*干员档案\s*={2,}", wikitext):
        return "operator"
    return "unknown"


def _fetch_voice_subpage(name: str, lang: str = "zh") -> list[dict[str, str]]:
    """尝试从「角色名/语音记录」子页面获取语音数据（离线模式直接短路）"""
    if _prts_is_offline():
        return []
    voice_title = f"{name}/语音记录"
    voice_wikitext = _get_page_wikitext(voice_title)
    if not voice_wikitext:
        return []
    return _extract_voice_lines(voice_wikitext, lang=lang)


# ──────────────────────────────────────────────
# 旧接口兼容：从 wikitext 提取（供 --source local 使用）
# ──────────────────────────────────────────────


def extract_operator_data_from_wikitext(wikitext: str, name: str) -> dict[str, Any]:
    """从 PRTS Wiki 的 wikitext 中提取角色信息

    此函数保留用于向后兼容，推荐使用 fetch_and_parse_prts() 获取更完整的数据。

    Returns:
        角色数据字典，含 ``_parse_report`` 子字典记录解析诊断信息。
        ``_parse_report`` 结构：
        - ``parsed_fields``: 成功提取的字段名列表
        - ``missing_fields``: 期望但未能提取的字段名列表
        - ``warnings``: 解析过程中的警告列表
        - ``wikitext_length``: 原始 wikitext 字符数
        - ``wikitext_snippet``: 前 200 字符预览（用于调试格式问题）
    """
    # 非字符串输入（如 None 或 JSON 数字）先安全规整，避免 len()/切片抛 TypeError
    wikitext = wikitext if isinstance(wikitext, str) else ("" if wikitext is None else str(wikitext))
    # 解析报告
    report: dict[str, Any] = {
        "parsed_fields": [],
        "missing_fields": [],
        "warnings": [],
        "wikitext_length": len(wikitext),
        "wikitext_snippet": wikitext[:200] if wikitext else "",
    }

    # 期望提取的字段
    expected_fields = ["race", "faction", "profession", "archives", "voice_lines"]

    data: dict[str, Any] = {
        "name_zh": name,
        "slug": to_slug(name),
        "source": "prts",
    }

    # 检测 wikitext 是否为空或过短
    if not wikitext or len(wikitext.strip()) < 20:
        report["warnings"].append(f"wikitext 过短或为空（{len(wikitext)} 字符），可能无法提取有效数据")
        data["_parse_report"] = report
        # 拷贝一份，避免后续 report["missing_fields"].append(...) 污染 expected_fields
        report["missing_fields"] = list(expected_fields)
        return data

    # 检测是否包含标准信息框（CharinfoV2 / Charinfo 是 PRTS 标准干员信息框，模板名本身不含“干员”二字）
    has_infobox = bool(
        re.search(r"\{\{\s*(?:CharinfoV2|Charinfo|敌人信息(?:/[A-Za-z0-9_-]+)?|干员)(?=[\s|}])", wikitext)
    )
    if not has_infobox:
        report["warnings"].append("未检测到标准信息框（CharinfoV2 / Charinfo / 敌人信息），页面格式可能非标准")

    # 提取种族（先求值再二选一记录，避免同时进入 parsed_fields 与 missing_fields）
    race_match = re.search(r"\|\s*种族\s*=\s*([^\n|]+)", wikitext)
    race_val = clean_wikitext(race_match.group(1)).strip() if race_match else ""
    if race_val:
        data["race"] = race_val
        report["parsed_fields"].append("race")
    else:
        alt_race = re.search(r"\|\s*race\s*=\s*([^\n|]+)", wikitext)
        alt_val = clean_wikitext(alt_race.group(1)).strip() if alt_race else ""
        if alt_val:
            data["race"] = alt_val
            report["parsed_fields"].append("race")
            report["warnings"].append("种族字段通过替代模式 (race=) 提取")
        else:
            report["missing_fields"].append("race")

    # 提取阵营
    faction_match = re.search(r"\|\s*(?:阵营|所属势力)\s*=\s*([^\n|]+)", wikitext)
    faction_val = clean_wikitext(faction_match.group(1)).strip() if faction_match else ""
    if faction_val:
        data["faction"] = faction_val
        report["parsed_fields"].append("faction")
    else:
        alt_faction = re.search(r"\|\s*(?:group|faction)\s*=\s*([^\n|]+)", wikitext)
        alt_fval = clean_wikitext(alt_faction.group(1)).strip() if alt_faction else ""
        if alt_fval:
            data["faction"] = alt_fval
            report["parsed_fields"].append("faction")
            report["warnings"].append("阵营字段通过替代模式提取")
        else:
            report["missing_fields"].append("faction")

    # 提取职业
    profession_match = re.search(r"\|\s*职业\s*=\s*([^\n|]+)", wikitext)
    profession_val = clean_wikitext(profession_match.group(1)).strip() if profession_match else ""
    if profession_val:
        data["profession"] = profession_val
        report["parsed_fields"].append("profession")
    else:
        report["missing_fields"].append("profession")

    # 提取档案
    archives = _extract_archives(wikitext)
    if archives:
        data["archives"] = archives
        report["parsed_fields"].append("archives")
        if len(archives) < 2:
            report["warnings"].append(f"仅提取到 {len(archives)} 条档案，可能不完整（通常 4+ 条）")
    else:
        report["missing_fields"].append("archives")
        report["warnings"].append("未能提取任何档案内容，Wikitext 格式可能不匹配")

    # 提取语音
    voice_lines = _extract_voice_lines(wikitext)
    if voice_lines:
        data["voice_lines"] = voice_lines
        report["parsed_fields"].append("voice_lines")
        if len(voice_lines) < 5:
            report["warnings"].append(f"仅提取到 {len(voice_lines)} 条语音，可能不完整")
    else:
        report["missing_fields"].append("voice_lines")
        report["warnings"].append("未能提取任何语音内容，Wikitext 格式可能不匹配")

    # 附加解析报告
    data["_parse_report"] = report
    return data


# ──────────────────────────────────────────────
# 本地文件解析
# ──────────────────────────────────────────────


def _extract_voice_from_markdown(md_text: str) -> list[dict[str, str]]:
    """从 Markdown 语音小节提取台词：支持表格 ``| 标题 | 台词 |`` 与列表 ``- 标题：台词``"""
    lines_out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(label: str, text: str) -> None:
        clean_label = re.sub(r"\*\*|`", "", label).strip()
        clean_text = re.sub(r"\*\*", "", text).strip()
        clean_text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", clean_text)
        key = (clean_label, clean_text)
        if clean_text and key not in seen:
            seen.add(key)
            lines_out.append({"label": clean_label, "text": clean_text})

    raw_lines = md_text.splitlines()
    header_words = {
        "标题",
        "语音标题",
        "语音",
        "类型",
        "名称",
        "label",
        "标签",
        "文本",
        "内容",
        "语音文本",
        "title",
        "text",
        "台词文本",
    }

    def _is_sep_row(line_text: str) -> bool:
        ls = line_text.strip()
        if not ls.startswith("|"):
            return False
        cs = [c.strip() for c in re.split(r"(?<!\\)\|", ls.strip("|"))]
        return bool(cs) and all(re.fullmatch(r":?-{2,}:?", c) for c in cs if c != "") and any("-" in c for c in cs)

    for idx, raw_line in enumerate(raw_lines):
        s = raw_line.strip()
        if not s:
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
            if not cells or not any(cells):
                continue
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            if len(cells) >= 2:
                # 表头识别：1) 下一非空行是 Markdown 分隔行（标准表格表头 100% 命中）；
                # 2) 前两列同时命中常见表头词（兼容无分隔行的简表，不误删真实语音标题）
                nxt = ""
                for look in raw_lines[idx + 1 :]:
                    if look.strip():
                        nxt = look
                        break
                c0_clean = re.sub(r"\*\*|`", "", cells[0]).strip().lower()
                c1_clean = re.sub(r"\*\*|`", "", cells[1]).strip().lower()
                if _is_sep_row(nxt) or (c0_clean in header_words and c1_clean in header_words):
                    continue
                _add(cells[0], cells[1])
            continue
        m_item = re.match(r"^(?:[-*+]\s+)?\*{0,2}([^：:\n]{1,40})\*{0,2}\s*[：:]\s*(.+)$", s)
        if m_item:
            _add(m_item.group(1), m_item.group(2))
    return lines_out


def parse_local_file(filepath: str) -> dict[str, Any]:
    """解析本地 Markdown 文件中的角色信息

    支持 YAML frontmatter、Markdown 标题分段（忽略代码围栏内的 ``#`` 行、合并同名节），
    并把普通小节汇入 ``archives``、语音/台词小节解析为 ``voice_lines``，
    使 ``context_annotator`` 能直接消费本地文件产出的数据（同时保留 ``section_<标题>`` 兼容键）。
    """
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {filepath}")
    if path.is_dir():
        raise IsADirectoryError(f"指定路径是目录而非文件: {filepath}")

    content = read_text_utf8(path).replace("\r\n", "\n").replace("\r", "\n")
    data: dict[str, Any] = {"source": "local", "filename": path.name}
    body_text = content

    fm_match = re.match(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", content, re.DOTALL)
    if fm_match:
        body_text = content[fm_match.end() :]
        for line in fm_match.group(1).splitlines():
            s = line.strip()
            if not s or s.startswith("#") or ":" not in s:
                continue
            key, _, value = s.partition(":")
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            if key:
                data[key] = value

    # 按行扫描 Markdown 标题并跟踪 ``` / ~~~ 围栏，避免代码块里的 # 注释被当成标题
    sections: list[tuple[str, str]] = []
    preamble_lines: list[str] = []
    cur_title: str | None = None
    cur_lines: list[str] = []
    fence_char = ""
    fence_len = 0

    for raw_line in body_text.split("\n"):
        stripped = raw_line.lstrip()
        fence_m = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if fence_m:
            run = fence_m.group(1)
            tail = fence_m.group(2).strip()
            ch = run[0]
            if not fence_char:
                fence_char, fence_len = ch, len(run)
            elif ch == fence_char and len(run) >= fence_len and tail.strip(ch) == "":
                fence_char, fence_len = "", 0
            if cur_title is not None:
                cur_lines.append(raw_line)
            else:
                preamble_lines.append(raw_line)
            continue

        head_m = None if fence_char else re.match(r"^#{1,6}[ \t]+(.+?)\s*#*\s*$", raw_line)
        if head_m:
            if cur_title is not None:
                sections.append((cur_title, "\n".join(cur_lines).strip()))
            cur_title = head_m.group(1).strip()
            cur_lines = []
        elif cur_title is not None:
            cur_lines.append(raw_line)
        else:
            preamble_lines.append(raw_line)

    if cur_title is not None:
        sections.append((cur_title, "\n".join(cur_lines).strip()))

    preamble_text = "\n".join(preamble_lines).strip()
    if preamble_text and not sections:
        sections.append(("正文", preamble_text))

    archives: list[dict[str, Any]] = []
    voice_lines: list[dict[str, str]] = []
    section_bucket: dict[str, list[str]] = {}

    for title, sec_body in sections:
        sec_key = f"section_{title}"
        if sec_body:
            section_bucket.setdefault(sec_key, []).append(sec_body)
        if not sec_body:
            continue
        if "语音" in title or "台词" in title or "voice" in title.lower():
            voice_lines.extend(_extract_voice_from_markdown(sec_body))
        else:
            cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", sec_body)
            cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", cleaned).strip()
            if cleaned:
                archives.append({"index": len(archives) + 1, "title": title, "text": cleaned})

    for sec_key, bodies in section_bucket.items():
        data[sec_key] = "\n\n".join(bodies)

    data["archives"] = archives
    data["voice_lines"] = voice_lines

    name_zh = str(data.get("name_zh") or data.get("name") or data.get("角色名") or path.stem).strip()
    data["name_zh"] = name_zh
    raw_slug = data.get("slug")
    if raw_slug is not None and str(raw_slug).strip():
        try:
            data["slug"] = validate_slug(str(raw_slug))
        except ValueError:
            logger.warning("本地文件 frontmatter 中的 slug %r 不合法，回退为自动生成", raw_slug)
            data["slug"] = to_slug(name_zh)
    else:
        data["slug"] = to_slug(name_zh)
    data["source"] = "local"
    data["source_url"] = str(data.get("source_url") or "")

    logger.info("已从本地文件解析 %d 条档案、%d 条语音台词: %s", len(archives), len(voice_lines), filepath)
    return data


# ──────────────────────────────────────────────
# 中文转拼音 slug
# ──────────────────────────────────────────────

# 角色名拼音映射表（从外部配置文件加载）
_PINYIN_MAP_PATH = assets.data_file("pinyin_map.json")
PINYIN_MAP: dict[str, str] = {}
if _PINYIN_MAP_PATH.exists():
    _pinyin_map_data = load_json_safe(_PINYIN_MAP_PATH)
    if isinstance(_pinyin_map_data, dict):
        PINYIN_MAP = _pinyin_map_data


_SLUG_WORDS_CACHE: list[tuple[str, list[str]]] | None = None


def _slug_words() -> list[tuple[str, list[str]]]:
    """构建排序后的词组 → 音节列表（长词组优先，同长按字典序，完全确定性）"""
    global _SLUG_WORDS_CACHE
    if _SLUG_WORDS_CACHE is None:
        merged: dict[str, str] = dict(PINYIN_MAP)
        merged.update(EXTRA_WORD_PINYIN)
        items: list[tuple[str, list[str]]] = []
        for word, py in merged.items():
            if not isinstance(word, str) or not word.strip():
                continue
            syllables = [s for s in re.split(r"[-\s]+", str(py).lower()) if re.fullmatch(r"[a-z0-9]+", s)]
            if syllables:
                items.append((word.strip(), syllables))
        items.sort(key=lambda kv: (-len(kv[0]), kv[0]))
        _SLUG_WORDS_CACHE = items
    return _SLUG_WORDS_CACHE


def _slug_from_builtin_pinyin(text: str) -> str:
    """用内置词组表 + 汉字拼音表 + NFKD 规范化生成可读 slug（不依赖任何可选第三方包）"""
    import unicodedata

    words = _slug_words()
    tokens: list[str] = []
    ascii_buf: list[str] = []

    def flush_ascii() -> None:
        if ascii_buf:
            buf = "".join(ascii_buf).strip("-")
            if buf:
                tokens.append(buf)
            ascii_buf.clear()

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        matched_word: str | None = None
        for word, syllables in words:
            if len(word) > n - i:
                continue
            if text.startswith(word, i):
                flush_ascii()
                tokens.extend(syllables)
                matched_word = word
                break
        if matched_word is not None:
            i += len(matched_word)
            continue

        if ch.isascii() and ch.isalnum():
            ascii_buf.append(ch.lower())
            i += 1
            continue

        py = CHAR_PINYIN.get(ch)
        if py:
            flush_ascii()
            tokens.append(py)
            i += 1
            continue

        # 非 ASCII 拉丁字母（如 š、é）通过 NFKD 去组合音符归入 ASCII 字母段
        if ch.isalpha():
            nfkd = unicodedata.normalize("NFKD", ch)
            ascii_part = "".join(c for c in nfkd if c.isascii() and c.isalnum())
            if ascii_part:
                ascii_buf.append(ascii_part.lower())
            else:
                # 西里尔/日文/韩文等文字字符：用码位 token 保留区分度，避免不同文字压成同一 slug
                flush_ascii()
                tokens.append(f"u{ord(ch):x}")
        else:
            # 标点、括号、空白、符号统一视为分隔符，不产出丑陋的 uxxxx 片段
            flush_ascii()
        i += 1

    flush_ascii()
    candidate = re.sub(r"-{2,}", "-", "-".join(t for t in tokens if t)).strip("-")
    return candidate if candidate and SLUG_RE.fullmatch(candidate) else ""


def to_slug(name: str) -> str:
    """将角色名转为符合 SLUG_RE 的非空 ASCII slug（跨环境逐字节一致、无双连字符）

    规则（按优先级）：
    1. 完整名称精确命中内置拼音映射表；
    2. 词组最长匹配 + 内置汉字拼音表（含 GB2312 全量 6763 字）确定性转写，
       拉丁扩展字母走 NFKD 去音符，标点括号作分隔符，生僻非拉丁文字用码位 token 保留区分度；
    3. 纯符号等无法提取可读片段的输入，统一回退 ``op-<sha1前8位>`` 稳定散列。

    运行时不再调用可选依赖 ``pypinyin``：彻底消除同一角色名在装/未装 pypinyin 的机器上
    生成不同 slug（拼音 vs op-hash）从而分裂 ``operators/<slug>/`` 目录的问题。
    """
    name = str(name or "").strip()

    # 1. 完整名称先查映射表
    mapped = PINYIN_MAP.get(name)
    if mapped:
        candidate = re.sub(r"[^a-z0-9]+", "-", str(mapped).lower()).strip("-")
        if candidate and SLUG_RE.fullmatch(candidate):
            return candidate

    # 2. 内置确定性拼音转写（有/无 pypinyin 结果完全一致）
    candidate = _slug_from_builtin_pinyin(name)
    if candidate and SLUG_RE.fullmatch(candidate):
        return candidate

    # 3. 兜底 slug 必须跨进程稳定且非空（不能用受 PYTHONHASHSEED 影响的内置 hash）
    safe_slug = f"op-{hashlib.sha1(name.encode('utf-8')).hexdigest()[:8]}"
    logger.info("角色名 %r 未提取到可读拼音/字母片段，使用稳定 hash slug: %s", name, safe_slug)
    return safe_slug


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def main() -> None:
    cli.require_assets()

    parser = argparse.ArgumentParser(
        description="明日方舟角色资料解析器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 从 PRTS Wiki 直接获取并解析角色信息
  python game_data_parser.py --source prts --name 阿米娅
  python game_data_parser.py --source prts --name 魔王

  # 解析本地 Markdown 文件
  python game_data_parser.py --source local --file ./raw_data/theresa.md

  # 仅生成 slug
  python game_data_parser.py --slug-only --name 特蕾西娅
        """,
    )

    parser.add_argument(
        "--source",
        choices=["prts", "local"],
        default="prts",
        help="资料来源",
    )
    parser.add_argument("--name", help="角色名称（中/英文）")
    parser.add_argument("--file", help="本地文件路径（--source local 时必填）")
    parser.add_argument(
        "--lang",
        choices=["zh", "en"],
        default="zh",
        help="语言偏好",
    )
    parser.add_argument(
        "--slug-only",
        action="store_true",
        help="仅输出 slug（角色名的 URL 安全标识符）",
    )
    parser.add_argument(
        "--metadata-only",
        action="store_true",
        help="仅输出元数据（slug + URL），不做 HTTP 请求",
    )
    parser.add_argument(
        "--output",
        help="输出文件路径（默认输出到 stdout）",
    )

    args = parser.parse_args()

    # 仅生成 slug
    if args.slug_only:
        if not args.name or not args.name.strip():
            parser.error("--slug-only 需要非空 --name 参数")
        result: dict[str, Any] = {"name": args.name.strip(), "slug": to_slug(args.name)}
        _output(result, args.output)
        return

    # 按来源解析
    if args.source == "local":
        if not args.file:
            parser.error("--source local 需要 --file 参数")
        # 输入文件是前置条件：缺失/目录/不可读应给出可读错误并以退出码 2 结束，而不是裸 traceback
        cli.require_input_file(args.file, "本地文件")
        try:
            result = parse_local_file(args.file)
        except (OSError, ValueError) as e:
            cli.fail_usage(f"本地文件解析失败: {e}")
            return
    elif args.source == "prts":
        if not args.name or not args.name.strip():
            parser.error("--source prts 需要非空 --name 参数")
        args.name = args.name.strip()

        if args.metadata_only:
            result = {
                **parse_prts_operator_name(args.name),
                "name_zh": args.name,
                "lang": args.lang,
                "note": "元数据模式，未获取页面内容。去掉 --metadata-only 可自动获取并解析。",
            }
        else:
            result = cast(dict[str, Any], fetch_and_parse_prts(args.name, args.lang))
            if result.get("error"):
                # 拉取失败绝不写入 --output（避免下游把 error JSON 当干员数据消费），
                # 错误详情打印到 stdout，退出码 1（运行期失败，区别于用法错误 2）。
                result["success"] = False
                cli.safe_print(json.dumps(result, ensure_ascii=False, indent=2))
                sys.exit(1)
    else:
        parser.error(f"不支持的来源: {args.source}")

    _output(result, args.output)


def _output(data: dict[str, Any], filepath: str | None = None) -> None:
    """输出 JSON 数据"""
    text = json.dumps(data, ensure_ascii=False, indent=2)
    if filepath:
        atomic_write_text(filepath, text)
    else:
        cli.safe_print(text)


if __name__ == "__main__":
    main()
