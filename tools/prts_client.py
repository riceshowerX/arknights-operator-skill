#!/usr/bin/env python3
"""
PRTS Wiki API 客户端 —— 统一的 API 调用、速率限制和错误处理

将原本分散在 story_extractor.py、phase_inferrer.py、game_data_parser.py
中的 PRTS API 调用逻辑集中管理，确保：
- 全局速率限制（基于单调时钟 time.monotonic，所有调用共享同一个计时器，线程安全）
- 指数退避重试（对超时、5xx、408、429 错误自动重试）
- 统一的错误处理和日志格式

用法：
    from prts_client import prts_api_get, fetch_page_categories, fetch_page_wikitext
"""

import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# 确保 tools 目录在 import 路径中，支持从任意位置运行
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from constants import (
    PRTS_API_URL,
    PRTS_REQUEST_INTERVAL,
    PRTS_REQUEST_TIMEOUT,
    PRTS_USER_AGENT,
)

logger = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# 全局速率限制（线程安全）
# ──────────────────────────────────────────────

_rate_lock = threading.Lock()
_last_request_time: float = 0.0

# 重试配置
_MAX_RETRIES = 5  # PRTS Wiki 不稳定，增加重试次数
_RETRY_BASE_DELAY = 0.5  # 秒，指数退避基数（0.5s, 1s, 2s, 4s, 8s）


def _rate_limit() -> None:
    """确保请求间隔 >= PRTS_REQUEST_INTERVAL（线程安全，使用单调时钟避免系统校时回拨）"""
    global _last_request_time
    with _rate_lock:
        now = time.monotonic()
        elapsed = now - _last_request_time
        if elapsed < PRTS_REQUEST_INTERVAL:
            time.sleep(PRTS_REQUEST_INTERVAL - elapsed)
            now = time.monotonic()
        _last_request_time = now


def _is_retryable_error(exc: Exception) -> bool:
    """判断异常是否可重试（5xx、408 请求超时、429 限流，以及超时/连接重置）"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code in (408, 429)
    return bool(isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)))


# ──────────────────────────────────────────────
# 核心 API 调用
# ──────────────────────────────────────────────


def prts_api_get(params: dict, timeout: int = PRTS_REQUEST_TIMEOUT) -> dict:
    """调用 PRTS MediaWiki API（含速率限制、重试和统一错误处理）

    对超时、5xx、408、429 自动指数退避重试（最多 _MAX_RETRIES 次，默认 5 次）。
    MediaWiki 业务错误（HTTP 200 但返回 ``{"error": ...}``，如页面不存在）和
    非对象 JSON 不做无意义重试，记录 warning 并返回空 dict。

    Args:
        params: API 参数 dict（format=json 会自动添加）
        timeout: 请求超时秒数

    Returns:
        API 响应 JSON dict，失败时返回空 dict
    """
    params = dict(params)
    params["format"] = "json"
    url = f"{PRTS_API_URL}?{urllib.parse.urlencode(params)}"

    last_error: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        _rate_limit()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": PRTS_USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    raise ValueError(f"PRTS API 返回非 JSON 对象（类型 {type(payload).__name__}）")
                if isinstance(payload.get("error"), dict):
                    err = payload["error"]
                    logger.warning(
                        "PRTS API 返回业务错误 code=%s info=%s（params=%s）",
                        err.get("code"),
                        str(err.get("info", ""))[:120],
                        params,
                    )
                    return {}
                return payload
        except Exception as e:
            last_error = e
            if attempt < _MAX_RETRIES - 1 and _is_retryable_error(e):
                delay = _RETRY_BASE_DELAY * (2**attempt)
                # 429 尊重 Retry-After 响应头（封顶 30s，避免异常大值卡死）
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    if retry_after and str(retry_after).isdigit():
                        delay = min(30.0, max(delay, float(retry_after)))
                logger.info("PRTS API 请求失败 (尝试 %d/%d): %s，%0.1f 秒后重试", attempt + 1, _MAX_RETRIES, e, delay)
                time.sleep(delay)
                continue
            # 不可重试或已达最大次数
            break

    logger.warning("PRTS API 请求最终失败: %s | params=%s", last_error, params)
    return {}


def _extract_pages(data: dict) -> list[dict]:
    """兼容 MediaWiki formatversion=1（dict）与 2（list）两种 query.pages 形态"""
    query = data.get("query") if isinstance(data, dict) else None
    if not isinstance(query, dict):
        return []
    pages = query.get("pages", {})
    out: list[dict] = []
    raw_items: list[object] = (
        list(pages.values()) if isinstance(pages, dict) else (list(pages) if isinstance(pages, list) else [])
    )
    for page in raw_items:
        if isinstance(page, dict) and "missing" not in page and "invalid" not in page:
            out.append(page)
    return out


def fetch_page_wikitext(page_title: str, follow_redirects: bool = True) -> str:
    """获取 PRTS 页面的 wikitext 内容

    Args:
        page_title: 页面标题
        follow_redirects: 是否跟随重定向（False 时**不传** ``redirects`` 参数——
            MediaWiki 布尔参数只要出现空值 ``redirects=""`` 仍会被视为 True）

    Returns:
        wikitext 字符串，失败或页面不存在时返回空字符串
    """
    if not page_title or is_offline():
        if is_offline():
            logger.info("离线模式：跳过 wikitext 获取 %s", page_title)
        return ""
    params: dict = {
        "action": "parse",
        "page": page_title,
        "prop": "wikitext",
    }
    if follow_redirects:
        params["redirects"] = "1"
    data = prts_api_get(params)
    parse = data.get("parse") if isinstance(data, dict) else None
    if not isinstance(parse, dict):
        return ""
    wikitext = parse.get("wikitext", "")
    if isinstance(wikitext, dict):
        wikitext = wikitext.get("*", "")
    return wikitext if isinstance(wikitext, str) else ""


# 分类标签的进程内缓存：同一页面只缓存成功拿到的响应（网络失败返回 {} 不写缓存，避免一次瞬断终身返回空分类）
_CATEGORY_CACHE: dict[str, list[str]] = {}

# 分类标签查询超时（秒）：分类只是辅助信息，不值得按 30s×5 次等下去
CATEGORY_QUERY_TIMEOUT = 12

OFFLINE_ENV = "ARKNIGHTS_OFFLINE"


def is_offline() -> bool:
    """是否显式声明离线（``ARKNIGHTS_OFFLINE=1``）"""
    return os.environ.get(OFFLINE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def fetch_page_categories(page_title: str) -> list[str]:
    """获取 PRTS 页面的分类标签

    Args:
        page_title: 页面标题

    Returns:
        分类标签列表（已去掉 "分类:" 前缀）；离线或请求失败时返回空列表
    """
    if is_offline():
        logger.info("离线模式：跳过分类查询 %s", page_title)
        return []
    cached = _CATEGORY_CACHE.get(page_title)
    if cached is not None:
        return list(cached)

    data = prts_api_get(
        {
            "action": "query",
            "titles": page_title,
            "prop": "categories",
            "cllimit": "50",
        },
        timeout=CATEGORY_QUERY_TIMEOUT,
    )
    if not data:
        # 网络/API 失败不缓存，给下次调用重试的机会
        return []
    categories: list[str] = []
    for page in _extract_pages(data):
        cats = page.get("categories", [])
        if not isinstance(cats, list):
            continue
        for cat in cats:
            if not isinstance(cat, dict):
                continue
            title = cat.get("title", "")
            if not isinstance(title, str) or not title:
                continue
            if title.startswith("分类:"):
                title = title[3:]
            categories.append(title)
    _CATEGORY_CACHE[page_title] = list(categories)
    return categories


def fetch_page_revisions(page_title: str) -> str:
    """获取 PRTS 页面的最新修订 wikitext（自动跟随重定向）

    兼容 formatversion=1（``revisions[0]["*"]``）与 formatversion=2
    （``slots.main["*"]``）两种返回结构。

    Args:
        page_title: 页面标题

    Returns:
        wikitext 字符串，失败或页面不存在时返回空字符串
    """
    if not page_title or is_offline():
        if is_offline():
            logger.info("离线模式：跳过 revisions 获取 %s", page_title)
        return ""
    data = prts_api_get(
        {
            "action": "query",
            "titles": page_title,
            "prop": "revisions",
            "rvprop": "content",
            "rvlimit": "1",
            "redirects": "1",
        }
    )
    pages = _extract_pages(data)
    if not pages:
        return ""
    revisions = pages[0].get("revisions", [])
    if not isinstance(revisions, list) or not revisions or not isinstance(revisions[0], dict):
        return ""
    rev = revisions[0]
    content = rev.get("*")
    if not isinstance(content, str):
        slots = rev.get("slots")
        main = slots.get("main") if isinstance(slots, dict) else None
        if isinstance(main, dict):
            content = main.get("*") or main.get("content")
    return content if isinstance(content, str) else ""


_ACTIVITY_TEMPLATE_RE = re.compile(r"\{\{\s*活动信息(?=[\s|}]|$)")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _split_template_segments(text: str) -> tuple[list[str], bool]:
    """把 ``{{活动信息`` 之后的模板体按顶层 ``|`` 切分，返回 (片段列表, 是否遇到外层闭合 ``}}``)。

    同时跟踪嵌套模板 ``{{...}}`` 与内链 ``[[页面|文字]]`` 的括号深度，
    保证内链里的竖线和嵌套模板里的竖线都不会切断字段。
    """
    segments: list[str] = []
    buf: list[str] = []
    brace_depth = 0
    link_depth = 0
    i = 0
    n = len(text)
    closed = False
    while i < n:
        if brace_depth == 0 and text.startswith("}}", i):
            segments.append("".join(buf))
            closed = True
            i += 2
            break
        if text.startswith("{{", i):
            brace_depth += 1
            buf.append("{{")
            i += 2
            continue
        if text.startswith("}}", i):
            if brace_depth > 0:
                brace_depth -= 1
            buf.append("}}")
            i += 2
            continue
        if text.startswith("[[", i):
            link_depth += 1
            buf.append("[[")
            i += 2
            continue
        if text.startswith("]]", i):
            if link_depth > 0:
                link_depth -= 1
            buf.append("]]")
            i += 2
            continue
        ch = text[i]
        if ch == "|" and brace_depth == 0 and link_depth == 0:
            segments.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if not closed:
        segments.append("".join(buf))
    return segments, closed


def _segments_to_fields(segments: list[str]) -> dict:
    info: dict = {}
    for segment in segments:
        if "=" not in segment:
            continue
        key, _, value = segment.partition("=")
        key = key.strip().strip("{}").strip()
        value = value.strip()
        if key and value and not key.startswith("{") and key.isprintable():
            info[key] = value
    return info


def fetch_activity_info(page_title: str) -> dict:
    """从 PRTS 活动页面提取第一个 ``{{活动信息 ...}}`` 模板数据

    从起始标签之后按顶层 ``|`` 流式扫描，跟踪 ``{{``/``}}`` 与 ``[[``/``]]`` 深度，
    在外层 ``}}`` 处精确停止，不会越界读取后续模板。
    """
    wikitext = fetch_page_revisions(page_title)
    if not wikitext:
        return {}

    # 先剔除 HTML 注释，避免解析被 <!-- ... --> 注释掉的旧模板
    clean = _HTML_COMMENT_RE.sub("", wikitext)
    m = _ACTIVITY_TEMPLATE_RE.search(clean)
    if not m:
        return {}
    tail = clean[m.end() :]
    segments, closed = _split_template_segments(tail)
    if not closed:
        logger.warning("页面 %r 的 {{活动信息}} 模板未正常闭合，已忽略不完整字段", page_title)
        # 未闭合模板极可能是页面本身截断，返回空避免拼出半真半假的配置
        return {}
    return _segments_to_fields(segments)


def _collect_template_fields(line: str, info: dict) -> None:
    """把模板文本按顶层 ``|`` 拆成 ``key=value`` 写入 ``info``（兼容保留接口）

    仅当整个字符串被一对完整闭合的 ``{{...}}`` 包裹时才剥离外壳；内嵌子模板
    或链接里的 ``|``、``}}`` 不会切断顶层字段，也不会把内层 ``名称=`` 泄漏到外层。
    """
    s = line.strip()
    if s.startswith("{{"):
        # 判断开头这个 {{ 的配对闭合位置是否恰好是字符串末尾
        depth = 0
        i = 0
        outer_close_end = -1
        while i < len(s):
            if s.startswith("{{", i):
                depth += 1
                i += 2
            elif s.startswith("}}", i):
                depth -= 1
                i += 2
                if depth == 0:
                    outer_close_end = i
                    break
            else:
                i += 1
        inner = s[2:-2] if outer_close_end == len(s) else s[2:]
        m_name = re.match(r"^\s*[^{}|]+", inner)
        if m_name and "|" in inner:
            s = inner[inner.index("|") :]

    s = s.strip()
    if s.startswith("|"):
        s = s[1:]
    # 追加哨兵闭合，保证未闭合尾字段也作为一段进入 segments（_split_template_segments 遇 depth=0 的 }} 收尾）
    segments, _ = _split_template_segments(s + "}}")
    info.update(_segments_to_fields(segments))


# ──────────────────────────────────────────────
# 便捷函数：带速率限制的 urlopen
# ──────────────────────────────────────────────


def rate_limited_urlopen(req: urllib.request.Request, timeout: int = PRTS_REQUEST_TIMEOUT):
    """带速率限制和重试的 urlopen 调用（兼容旧接口）

    对超时和 5xx 错误自动指数退避重试。
    返回响应对象，调用方负责读取和关闭。

    .. deprecated::
        3.8.0 起仓库内已无调用方（统一走 :func:`prts_api_get`）。
        保留仅为兼容外部脚本；新代码请用 ``prts_api_get`` / ``fetch_page_wikitext``。
    """
    last_error: Exception | None = None
    for attempt in range(_MAX_RETRIES):
        _rate_limit()
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except Exception as e:
            last_error = e
            if attempt < _MAX_RETRIES - 1 and _is_retryable_error(e):
                delay = _RETRY_BASE_DELAY * (2**attempt)
                logger.info("urlopen 失败 (尝试 %d/%d): %s，%0.1f 秒后重试", attempt + 1, _MAX_RETRIES, e, delay)
                time.sleep(delay)
                continue
            break

    raise last_error  # type: ignore[misc]


def _reset_category_cache() -> None:
    """清空分类缓存（测试用）"""
    _CATEGORY_CACHE.clear()
