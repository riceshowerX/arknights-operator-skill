#!/usr/bin/env python3
"""
PRTS Wiki API 客户端 —— 统一的 API 调用、速率限制和错误处理

将原本分散在 story_extractor.py、phase_inferrer.py、game_data_parser.py
中的 PRTS API 调用逻辑集中管理，确保：
- 全局速率限制（所有调用共享同一个计时器，线程安全）
- 指数退避重试（对超时和 5xx 错误自动重试）
- 统一的错误处理和日志格式

用法：
    from prts_client import prts_api_get, fetch_page_categories, fetch_page_wikitext
"""

import json
import logging
import os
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
    """确保请求间隔 >= PRTS_REQUEST_INTERVAL（线程安全）"""
    global _last_request_time
    with _rate_lock:
        elapsed = time.time() - _last_request_time
        if elapsed < PRTS_REQUEST_INTERVAL:
            time.sleep(PRTS_REQUEST_INTERVAL - elapsed)
        _last_request_time = time.time()


def _is_retryable_error(exc: Exception) -> bool:
    """判断异常是否可重试"""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500  # 5xx 可重试，4xx 不可
    return bool(isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)))


# ──────────────────────────────────────────────
# 核心 API 调用
# ──────────────────────────────────────────────


def prts_api_get(params: dict, timeout: int = PRTS_REQUEST_TIMEOUT) -> dict:
    """调用 PRTS MediaWiki API（含速率限制、重试和统一错误处理）

    对超时和 5xx 错误自动指数退避重试（最多 _MAX_RETRIES 次，默认 5 次）。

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
                payload: dict = json.loads(resp.read().decode("utf-8"))
                return payload
        except Exception as e:
            last_error = e
            if attempt < _MAX_RETRIES - 1 and _is_retryable_error(e):
                delay = _RETRY_BASE_DELAY * (2**attempt)
                logger.info("PRTS API 请求失败 (尝试 %d/%d): %s，%0.1f 秒后重试", attempt + 1, _MAX_RETRIES, e, delay)
                time.sleep(delay)
                continue
            # 不可重试或已达最大次数
            break

    logger.warning("PRTS API 请求最终失败: %s | params=%s", last_error, params)
    return {}


def fetch_page_wikitext(page_title: str, follow_redirects: bool = True) -> str:
    """获取 PRTS 页面的 wikitext 内容

    Args:
        page_title: 页面标题
        follow_redirects: 是否跟随重定向

    Returns:
        wikitext 字符串，失败时返回空字符串
    """
    data = prts_api_get(
        {
            "action": "parse",
            "page": page_title,
            "prop": "wikitext",
            "redirects": "true" if follow_redirects else "",
        }
    )
    wikitext: str = data.get("parse", {}).get("wikitext", {}).get("*", "")
    return wikitext


# 分类标签的进程内缓存：同一页面只查一次（失败也缓存，避免离线时反复重试）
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
    categories: list[str] = []
    for page in data.get("query", {}).get("pages", {}).values():
        for cat in page.get("categories", []):
            title: str = cat.get("title", "")
            if title.startswith("分类:"):
                title = title[3:]
            categories.append(title)
    _CATEGORY_CACHE[page_title] = list(categories)
    return categories


def fetch_page_revisions(page_title: str) -> str:
    """获取 PRTS 页面的最新修订 wikitext

    Args:
        page_title: 页面标题

    Returns:
        wikitext 字符串，失败时返回空字符串
    """
    data = prts_api_get(
        {
            "action": "query",
            "titles": page_title,
            "prop": "revisions",
            "rvprop": "content",
            "rvlimit": "1",
        }
    )
    pages = data.get("query", {}).get("pages", {})
    if not pages:
        return ""
    page = next(iter(pages.values()))
    revisions = page.get("revisions", [])
    if not revisions:
        return ""
    page_content: str = revisions[0].get("*", "")
    return page_content


def fetch_activity_info(page_title: str) -> dict:
    """从 PRTS 活动页面提取 {{活动信息}} 模板数据

    Args:
        page_title: 活动页面标题

    Returns:
        活动信息 dict
    """
    wikitext = fetch_page_revisions(page_title)
    if not wikitext:
        return {}

    info: dict = {}
    in_template = False
    depth = 0
    for line in wikitext.split("\n"):
        opens = line.count("{{")
        closes = line.count("}}")
        if not in_template:
            # 只在模板外才识别起始行：一旦进入模板，后续行里出现的「活动信息」
            # 不得重置 depth（否则会把已累积的深度清零，重新开始吞后面的内容）。
            if "活动信息" in line and opens:
                in_template = True
                depth = opens - closes
                # 先收集本行字段再判闭合：单行模板 {{活动信息|名称=X}} 的字段就在本行
                _collect_template_fields(line, info)
                if depth <= 0:
                    break
            continue

        # 模板内：先收集本行字段，再按本行净深度推进
        _collect_template_fields(line, info)
        depth += opens - closes
        if depth <= 0:
            break

    return info


def _collect_template_fields(line: str, info: dict) -> None:
    """把模板行按顶层 ``|`` 拆成 ``key=value`` 写入 ``info``。

    嵌套模板内部的 ``|`` 不算字段分隔符（``{{color|red|警告}}`` 这类写法不能
    拆成 ``color=red`` 与 ``警告`` 两个字段）。

    行首的 ``{{`` 属于**外层**模板自身（``{{活动信息|名称=X}}``），不是一层嵌套，
    跳过它才能让单行模板的字段被正确切分；``}}`` 同理只在已处于嵌套层时递减，
    保证 depth 不会因为外层闭合而被减成负数。
    """
    depth = 0
    segments: list[str] = []
    current: list[str] = []
    i = 2 if line.lstrip().startswith("{{") else 0
    n = len(line)
    while i < n:
        if line.startswith("{{", i):
            depth += 1
            current.append("{{")
            i += 2
            continue
        if line.startswith("}}", i):
            if depth > 0:
                depth -= 1
                current.append("}}")
            # depth == 0 时这是**外层**模板自身的闭合符，不属于任何字段值
            i += 2
            continue
        ch = line[i]
        if ch == "|" and depth == 0:
            segments.append("".join(current))
            current = []
            i += 1
            continue
        current.append(ch)
        i += 1
    segments.append("".join(current))

    for segment in segments:
        if "=" not in segment:
            continue
        key, _, value = segment.partition("=")
        key = key.strip()
        value = value.strip()
        if key and value and not key.startswith("{"):
            info[key] = value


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
