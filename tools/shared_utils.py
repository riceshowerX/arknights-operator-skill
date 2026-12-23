#!/usr/bin/env python3
"""
共享工具函数 —— 跨模块复用的通用工具

包含：
- slug 验证（防止路径遍历）
- 句子分割
- 路径安全验证
- 日志配置
"""

import contextlib
import json
import logging
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中，支持从任意位置运行
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from constants import SLUG_RE

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# Slug 验证
# ──────────────────────────────────────────────


def validate_slug(slug: str) -> str:
    """验证 slug 格式，防止路径遍历和非法字符

    Args:
        slug: 角色标识符

    Returns:
        验证通过的 slug

    Raises:
        ValueError: slug 格式不合法（含非字符串类型或操作系统保留设备名）
    """
    if not isinstance(slug, str):
        raise ValueError(f"非法 slug: 类型必须为字符串，实际为 {type(slug).__name__}")
    slug = slug.strip()
    if not SLUG_RE.fullmatch(slug):
        raise ValueError(
            f"非法 slug: '{slug}'。slug 只能包含小写字母、数字和连字符，且不能以连字符开头。示例: te-lei-xi-ya"
        )
    if slug.lower() in _WINDOWS_RESERVED_SLUGS:
        raise ValueError(f"非法 slug: '{slug}' 是 Windows 系统保留设备名，不能作为目录名。")
    return slug


#: Windows 保留设备名（跨平台一律拦截，避免 Windows 用户/CI 建目录时报 WinError）
_WINDOWS_RESERVED_SLUGS = frozenset(
    {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}
)


# ──────────────────────────────────────────────
# 路径安全验证
# ──────────────────────────────────────────────


def validate_path(path: str, allowed_prefixes: list[str] | None = None) -> str:
    """验证文件路径是否在允许范围内，防止路径遍历攻击

    使用 Path.relative_to() 做精确前缀匹配，避免 startswith 绕过。

    Args:
        path: 待验证的路径
        allowed_prefixes: 允许的目录前缀列表，默认 [cwd, home, /tmp]

    Returns:
        解析后的绝对路径

    Raises:
        ValueError: 路径不在允许范围内
    """
    if allowed_prefixes is None:
        allowed_prefixes = [
            str(Path.cwd()),
            str(Path.home()),
            "/tmp",
        ]

    resolved = Path(path).resolve()
    for prefix in allowed_prefixes:
        prefix_path = Path(prefix).resolve()
        try:
            resolved.relative_to(prefix_path)
            return str(resolved)
        except ValueError:
            continue

    raise ValueError(f"安全限制：路径 '{path}' 不在允许的目录内。允许的目录: {', '.join(allowed_prefixes)}")


# ──────────────────────────────────────────────
# 句子分割
# ──────────────────────────────────────────────

# 默认分句符（keep="" 时的历史行为）
_SENTENCE_SPLIT_DEFAULT_RE = re.compile(r"[。！？!?\n]+")

# 自定义分句符 → 预编译正则缓存（`keep` 取值极少，字典天然有界）
_KEEP_SPLIT_CACHE: dict[str, re.Pattern[str]] = {}


def split_sentences(text: str, keep: str = "") -> list[str]:
    """将文本分割为句子

    两种模式：

    * ``keep=""``（默认，历史行为）：按中文标点（。！？）、英文 !? 及换行切分
      （不含英文句点 ``.``，避免拆断小数与缩写），先保护省略号（``……`` / ``...``）再切分。
    * ``keep="。！？；…—"`` 这类非空字符串：**直接把这些字符当作分句符**
      （不做省略号保护、不改写文本），用于让各模块保留自己原有的标点集——
      「实现 1 份、行为 N 份」，避免合并标点集导致数值漂移。

    Args:
        text: 输入文本
        keep: 自定义分句符集合（每个字符都视为分隔符）；空字符串走默认模式。

    Returns:
        句子列表（已 strip，且过滤空串）
    """
    if text is None:
        return []
    if not isinstance(text, str):
        text = str(text)
    if keep:
        pattern = _KEEP_SPLIT_CACHE.get(keep)
        if pattern is None:
            pattern = re.compile("[" + "".join(re.escape(ch) for ch in keep) + "]+")
            _KEEP_SPLIT_CACHE[keep] = pattern
        return [p.strip() for p in pattern.split(text) if p.strip()]

    # 先保护省略号
    text = text.replace("……", "\x00ELLIPSIS\x00")
    text = text.replace("...", "\x00ELLIPSIS\x00")

    # 按标点分割
    parts = _SENTENCE_SPLIT_DEFAULT_RE.split(text)

    # 恢复省略号
    parts = [p.replace("\x00ELLIPSIS\x00", "……") for p in parts]

    return [p.strip() for p in parts if p.strip()]


# ──────────────────────────────────────────────
# 日志配置
# ──────────────────────────────────────────────


def setup_logging(name: str = "arknights-operator-skill", level: int = logging.INFO) -> logging.Logger:
    """配置统一的日志格式

    Args:
        name: logger 名称
        level: 日志级别

    Returns:
        配置好的 logger
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
        logger.addHandler(handler)
    logger.setLevel(level)
    return logger


# ──────────────────────────────────────────────
# 原子写入
# ──────────────────────────────────────────────


#: JSON 解析转义序列可能产生的孤立 UTF-16 代理项（正常 BMP 汉字 / UCS4 emoji 不在此范围）
_LONE_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _escape_lone_surrogates(text: str) -> str:
    """将孤立代理项字符转义为字面 ``\\uXXXX``，避免 UTF-8 写文件抛 UnicodeEncodeError。

    JSON 文件经 ``json.loads`` 读回时字面 ``\\uXXXX`` 会还原为原码点，JSON 合法性不受影响。
    """
    if not isinstance(text, str):
        text = str(text)
    return _LONE_SURROGATE_RE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", text)


def atomic_write_json(filepath: str | Path, data: Any, indent: int = 2) -> None:
    """原子写入 JSON 文件

    先写入临时文件，再原子性重命名，防止写入中断导致文件损坏。
    若目标文件已存在，保留其原有权限位（避免 mkstemp 的 0600 覆盖 0644）；
    新文件按 0644 写入，换行固定为 LF（跨平台字节一致）。

    Args:
        filepath: 目标文件路径
        data: 要写入的数据
        indent: JSON 缩进
    """
    filepath = Path(filepath)
    filepath.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(
        dir=filepath.parent,
        prefix=f".{filepath.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            payload = _escape_lone_surrogates(json.dumps(data, ensure_ascii=False, indent=indent))
            f.write(payload)
            f.write("\n")
        mode = stat.S_IMODE(filepath.stat().st_mode) if filepath.exists() else 0o644
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, filepath)
    except BaseException:
        # 写入失败时清理临时文件
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def atomic_write_text(filepath: str | Path, text: str) -> None:
    """原子写入文本文件（与 atomic_write_json 同构，内容不做任何改写）

    先写入临时文件，再原子性重命名，防止写入中断导致文件损坏。
    若目标文件已存在，保留其原有权限位；新文件按 0644 写入。

    Args:
        filepath: 目标文件路径
        text: 要写入的文本（逐字节写出，不追加换行）
    """
    filepath = Path(filepath)
    filepath.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_path = tempfile.mkstemp(
        dir=filepath.parent,
        prefix=f".{filepath.name}.",
        suffix=".tmp",
    )
    try:
        safe_text = _escape_lone_surrogates(text)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(safe_text)
        mode = stat.S_IMODE(filepath.stat().st_mode) if filepath.exists() else 0o644
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, filepath)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise


def load_json_safe(filepath: str | Path) -> Any:
    """安全加载 JSON 文件，文件不存在、不可读或格式错误时返回 None

    内部走 read_text_utf8（BOM / GB18030 不再崩溃）；UTF-8 BOM 由
    read_text_utf8 剥离，避免 json.loads 抛 "Unexpected UTF-8 BOM"。

    Args:
        filepath: JSON 文件路径

    Returns:
        解析后的 JSON 值（dict / list / str / int / bool / float）或 None；
        调用方若需要 dict 应自行 isinstance(data, dict) 判断
    """
    filepath = Path(filepath)
    if not filepath.exists() or filepath.is_dir():
        return None
    try:
        return json.loads(read_text_utf8(filepath))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None


class InputFileError(Exception):
    """必需的输入文件无法读取或解析（CLI 应映射为退出码 2）。

    背景：各工具的 ``main()`` 原本直接 ``json.loads(read_text_utf8(path))``，
    路径写错或文件损坏时会把 ``FileNotFoundError`` / ``JSONDecodeError``
    的整段 traceback 抛给用户，且退出码是 1（运行期失败）而不是 2
    （用法/前置错误）。本异常配合 :func:`load_json_required` 把这类
    「输入没给对」统一收敛成一条可读的错误信息。
    """

    def __init__(self, filepath: str | Path, reason: str) -> None:
        self.filepath = Path(filepath)
        self.reason = reason
        super().__init__(f"输入文件不可用：{self.filepath}（{reason}）")


def load_json_required(filepath: str | Path) -> dict:
    """加载**必需**的 JSON 输入文件，失败时抛 :class:`InputFileError`。

    与 :func:`load_json_safe` 的区别：本函数用于「没有它就无法继续」的
    输入（``--context-json`` 等），不静默返回 None。

    Args:
        filepath: JSON 文件路径

    Returns:
        解析后的顶层对象（必须是 dict）

    Raises:
        InputFileError: 文件不存在 / 不可读 / 非合法 JSON / 顶层不是对象
    """
    path = Path(filepath)
    if not path.exists():
        raise InputFileError(path, "文件不存在")
    if path.is_dir():
        raise InputFileError(path, "路径是目录而不是文件")
    try:
        data = json.loads(read_text_utf8(path))
    except json.JSONDecodeError as exc:
        raise InputFileError(path, f"不是合法 JSON：{exc}") from exc
    except OSError as exc:
        raise InputFileError(path, f"读取失败：{exc}") from exc
    if not isinstance(data, dict):
        raise InputFileError(path, f"顶层应为 JSON 对象，实际是 {type(data).__name__}")
    return data


# ──────────────────────────────────────────────
# 文本读取（编码兼容）
# ──────────────────────────────────────────────


def read_text_utf8(filepath: str | Path) -> str:
    """读取文本文件，兼容 UTF-8 / UTF-8 BOM / GB18030

    回退链：utf-8-sig（含无 BOM 的 UTF-8）→ utf-8 → gb18030。
    命中 gb18030 时必定 logger.warning，避免「乱码被当正常文本」的静默错误。

    Args:
        filepath: 文件路径

    Returns:
        文件文本内容（任何情况下都不抛 UnicodeDecodeError）

    Raises:
        OSError: 文件不存在或不可读（保持调用方原有的异常语义）
    """
    filepath = Path(filepath)
    raw = filepath.read_bytes()

    # utf-8-sig 同时覆盖「带 BOM」与「不带 BOM」两种情况
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass

    try:
        text = raw.decode("gb18030")
    except UnicodeDecodeError:
        logger.warning(
            "文件 %s 既非 UTF-8 也非 GB18030，已用 UTF-8 + replace 兜底解码（可能乱码）",
            filepath,
        )
        return raw.decode("utf-8", errors="replace")

    logger.warning("文件 %s 不是合法 UTF-8，已按 GB18030 解码，建议另存为 UTF-8", filepath)
    return text


# ──────────────────────────────────────────────
# 正则安全工具（AST 级 ReDoS 防护，统一实现）
# ──────────────────────────────────────────────

# Python 3.11+ 用 re._parser，3.10 回退 sre_parse
try:
    import re._parser as _sre_parse
except ImportError:
    import sre_parse as _sre_parse

# 正则复杂度限制（统一常量）
_MAX_PATTERN_LENGTH = 500  # 单条正则最大字符数
_MAX_QUANTIFIED_GROUPS = 3  # 量词修饰的捕获/非捕获组最大嵌套层数
_MAX_TOTAL_QUANTIFIERS = 20  # 单条正则中量词总数上限

# 已知的 ReDoS 危险模式（补充 AST 检测无法覆盖的边界情况）
# 注意：使用 r-string，\1 写成 \\1 以避免被当作反向引用
# v3.7.0：捕获组后跟量词只在「组内已有量词」时才危险（(a+)+ / (\d{2,})*）；
# 组内仅交替不算（(a|b)+ 是安全的），交替是否重叠交给 AST 判定，
# 避免把 (ab)+ 这类正常写法一律判成 ReDoS。
# v3.8.0：删掉「组内量词 + 组外量词」这条捕获组正则，以及「多个 \d 量词」那条 ——
# 前者把 (\d+\.\d+)+ 这种有分隔符的常见正则误判（实测可复现），后者误判
# \d{4}-\d{2}-\d{2}。两种结构是否危险取决于「组内有无强制分隔符」，
# AST 的 _is_pure_quantifier_chain 已能准确区分，文本正则只会添乱。
_REDOS_DANGEROUS = re.compile(
    r"\.\*\.\*|"  # 连续贪婪匹配
    r"\(\?:\.\*\)\*|"  # 非捕获组贪婪匹配后跟量词
    r"\(\.\*\)[+*]"  # 捕获组贪婪匹配后跟量词
)


def analyze_regex_safety(pattern: str) -> list[str]:
    """AST 级别分析正则表达式的 ReDoS 风险（统一核心实现）。

    使用 _sre_parse 解析正则 AST，准确识别：
    - 量词修饰的子组内部是否也包含量词（嵌套量词，按真实栈深度计算）
    - 量词直接嵌套形成的纯量词链（同一段文本可被任意切分）
    - 量词修饰子模式中的重叠交替分支
    - 全 AST 递归统计的量词总数超限

    同时做长度检查与已知危险文本模式补充检测。

    Args:
        pattern: 正则表达式字符串

    Returns:
        风险描述列表，空列表表示安全。
        单一来源实现，供 safe_compile_regex / canon_checker 共用。
    """
    if not isinstance(pattern, str) or not pattern.strip():
        return ["正则表达式为空或不是字符串"]

    risks: list[str] = []

    # 1. 长度检查
    if len(pattern) > _MAX_PATTERN_LENGTH:
        risks.append(f"正则过长 ({len(pattern)} > {_MAX_PATTERN_LENGTH})")
        return risks

    # 2. 正则模式补充检测（AST 难以覆盖的危险模式）
    if _REDOS_DANGEROUS.search(pattern):
        risks.append("匹配已知 ReDoS 危险模式")

    # 3. AST 级检测
    try:
        parsed = _sre_parse.parse(pattern)
    except re.error as e:
        risks.append(f"正则语法错误: {e}")
        return risks

    def _has_quantifier(sub) -> bool:
        """子模式（含子组与交替分支）内是否出现量词"""
        for op, av in sub:
            if op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                return True
            if op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4 and _has_quantifier(av[3]):
                return True
            if (
                op == _sre_parse.BRANCH
                and isinstance(av, tuple)
                and len(av) >= 2
                and any(_has_quantifier(b) for b in av[1])
            ):
                return True
        return False

    def _count_quantifiers(sub) -> int:
        """递归统计整个 AST（含子组与每个交替分支）中的量词个数"""
        total = 0
        for op, av in sub:
            if op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                total += 1
                if isinstance(av, tuple) and len(av) >= 3:
                    total += _count_quantifiers(av[2])
            elif op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4:
                total += _count_quantifiers(av[3])
            elif op == _sre_parse.BRANCH and isinstance(av, tuple) and len(av) >= 2:
                total += sum(_count_quantifiers(b) for b in av[1])
        return total

    def _is_pure_quantifier_chain(sub) -> bool:
        """子模式是否「只有量词」（不含字面/字符类分隔符）

        ``(a+)+`` / ``(?:a+)+`` / ``(a+a+)+`` 属于这一类 —— 同一串字符可以
        在任意位置切分给各次迭代，回溯指数级。
        ``(ab+)+`` / ``(\\d+\\.\\d+)+`` 有强制分隔符（a / .），每次迭代的切分
        唯一，最多多项式级，不在此列，避免把正常正则误判为危险。
        """
        seen_quant = False
        for op, av in sub:
            if op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                seen_quant = True
                continue
            if op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4:
                if _is_pure_quantifier_chain(av[3]):
                    seen_quant = True
                    continue
                return False
            return False
        return seen_quant

    def _serialize(sub) -> str:
        """把 AST 子模式还原成近似正则文本，用于判断分支重叠。"""
        parts: list[str] = []
        for op, av in sub:
            if op == _sre_parse.LITERAL:
                parts.append(chr(av))
            elif op == _sre_parse.NOT_LITERAL:
                parts.append(f"[^{chr(av)}]")
            elif op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                inner = _serialize(av[2]) if isinstance(av, tuple) and len(av) >= 3 else ""
                parts.append(f"{inner}*")
            elif op in (_sre_parse.IN, _sre_parse.ANY):
                parts.append("[.]")
            elif op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4:
                parts.append(_serialize(av[3]))
            elif op == _sre_parse.BRANCH and isinstance(av, tuple) and len(av) >= 2:
                parts.append("(" + "|".join(_serialize(b) for b in av[1]) + ")")
            else:
                parts.append(f"<{op}>")
        return "".join(parts)

    def _first_unit(sub) -> str | None:
        """子模式的首个匹配单元（字面字符 / 字符类 / 分组）。"""
        for op, av in sub:
            if op == _sre_parse.LITERAL:
                return chr(av)
            if op in (_sre_parse.IN, _sre_parse.ANY, _sre_parse.NOT_LITERAL):
                return "<class>"
            if op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4:
                return _first_unit(av[3])
            if op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                return None  # 可空元素，无法据此判定
            return None
        return None

    def _branches_overlap(branch_av) -> bool:
        """分支是否存在重叠选择支（一方是另一方的前缀，或首单元相同）。

        ``(?:a|aa)+`` 这类「一条分支是另一条前缀」的写法没有嵌套量词，
        旧实现的多层嵌套检查看不到它，但同样会指数级回溯。
        """
        if not (isinstance(branch_av, tuple) and len(branch_av) >= 2):
            return False
        alts = list(branch_av[1])
        serialized = [_serialize(a) for a in alts]
        # 可空分支 + 其他分支：等价于「前缀被提前提取」的 (?:a|aa)，
        # _sre_parse 会把它解析为 [LITERAL a, BRANCH([], [a])] —— 空分支即重叠信号
        if any(s == "" for s in serialized) and len(alts) >= 2:
            return True
        for i in range(len(alts)):
            for j in range(i + 1, len(alts)):
                si, sj = serialized[i], serialized[j]
                if si and sj and (si.startswith(sj) or sj.startswith(si)):
                    return True
                fi, fj = _first_unit(alts[i]), _first_unit(alts[j])
                if fi is not None and fi == fj:
                    return True
        return False

    def _has_quantified_overlap(sub) -> bool:
        """量词修饰的子模式里是否存在重叠分支（含往下一层的分支）。"""
        for op, av in sub:
            if op == _sre_parse.BRANCH and _branches_overlap(av):
                return True
            if (
                op == _sre_parse.SUBPATTERN
                and isinstance(av, tuple)
                and len(av) >= 4
                and _has_quantified_overlap(av[3])
            ):
                return True
        return False

    def _has_backref(sub) -> bool:
        """递归检查 AST 子模式中是否含反向引用（\\1..\\99）"""
        for op, av in sub:
            if op in (_sre_parse.GROUPREF, _sre_parse.GROUPREF_EXISTS):
                return True
            if op == _sre_parse.SUBPATTERN and isinstance(av, tuple) and len(av) >= 4:
                if _has_backref(av[3]):
                    return True
            elif op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT) and isinstance(av, tuple) and len(av) >= 3:
                if _has_backref(av[2]):
                    return True
            elif (
                op == _sre_parse.BRANCH
                and isinstance(av, tuple)
                and len(av) >= 2
                and any(_has_backref(b) for b in av[1])
            ):
                return True
        return False

    def _walk(node, quant_depth: int = 0) -> None:
        # quant_depth 表示当前递归栈上的量词嵌套深度（离开子模式即随栈帧回收），
        # 修复旧实现用 nonlocal 累加器只增不减导致兄弟分支 (a+)+(b+)+... 误报嵌套 4 层的问题。
        for item in node:
            op = item[0]
            av = item[1]

            # 量词：* + ? {m,n}
            if op in (_sre_parse.MAX_REPEAT, _sre_parse.MIN_REPEAT):
                repeat_args = av  # (min, max, subpattern)
                if not isinstance(repeat_args, tuple) or len(repeat_args) < 3:
                    continue
                sub = repeat_args[2]
                cur_quant_depth = quant_depth + 1

                # 检查子模式内部是否包含量词 → 嵌套量词
                has_inner_quant = _has_quantifier(sub)

                if cur_quant_depth > _MAX_QUANTIFIED_GROUPS and has_inner_quant:
                    risks.append(f"嵌套量词层数 {cur_quant_depth} > {_MAX_QUANTIFIED_GROUPS}")

                # 量词重复的子模式是「纯量词链」（如 (a+)+ / (?:a+)+ / (a+a+)+）：
                # 每次迭代的切分点都不唯一，回溯呈指数级。
                if _is_pure_quantifier_chain(sub) and has_inner_quant:
                    risks.append("量词直接嵌套（如 (?:a+)+），同一段文本可被任意切分，存在指数级回溯风险")

                # 量词修饰的子模式内含重叠选择支 → 指数级回溯（(?:a|aa)+$）
                if _has_quantified_overlap(sub):
                    risks.append("重叠选择支被量词修饰（如 (?:a|aa)+），存在指数级回溯风险")

                # 量词内包含反向引用（如 (?:\1)+ / (a+\1)+）或紧随量词的 \1+（如 ^(a+)\1+$）：
                # 捕获内容长度可变且需逐种切分回填匹配，回溯组合爆炸
                if _has_backref(sub):
                    risks.append("反向引用与量词组合（如 \\1+ 或组内含反向引用），存在指数级回溯风险")

                # 递归分析子模式
                _walk(sub, cur_quant_depth)

            # 子组 / 捕获组（非量词直接修饰的普通子组不改变量词深度基线）
            elif op == _sre_parse.SUBPATTERN:
                sub_args = av
                if isinstance(sub_args, tuple) and len(sub_args) >= 4:
                    _walk(sub_args[3], quant_depth)

            # 交替分支 (a|b)：逐分支递归
            elif op == _sre_parse.BRANCH:
                branches = av
                if isinstance(branches, tuple) and len(branches) >= 2:
                    for branch in branches[1]:
                        _walk(branch, quant_depth)

    _walk(parsed)

    # 4. 量词总数检查（递归统计全部层级）
    total_quantifiers = _count_quantifiers(parsed)
    if total_quantifiers > _MAX_TOTAL_QUANTIFIERS:
        risks.append(f"量词总数 {total_quantifiers} > {_MAX_TOTAL_QUANTIFIERS}")

    # 同一条风险可能被文本正则与 AST 各命中一次：去重且保持首次出现顺序
    return list(dict.fromkeys(risks))


def safe_compile_regex(pattern: str, max_length: int = 500) -> re.Pattern | None:
    """安全编译正则表达式，防止 ReDoS（基于 AST 级统一实现）。

    内部调用 analyze_regex_safety 做完整检测，检测通过才编译。
    保留宽松接口：不安全时返回 None（不抛异常），便于调用方优雅降级。

    Args:
        pattern: 正则表达式字符串
        max_length: 最大允许长度（向后兼容参数，实际限制由 _MAX_PATTERN_LENGTH 统一控制）

    Returns:
        编译后的正则对象，不安全或编译失败时返回 None
    """
    if not isinstance(pattern, str) or not pattern:
        logger.warning("正则表达式为空或类型非法，拒绝编译")
        return None
    # 兼容旧 max_length 参数：若调用方传入更严格的限制则优先采用
    effective_max = min(max_length, _MAX_PATTERN_LENGTH) if max_length else _MAX_PATTERN_LENGTH
    if len(pattern) > effective_max:
        logger.warning("正则表达式过长 (%d 字符)，拒绝编译", len(pattern))
        return None

    risks = analyze_regex_safety(pattern)
    if risks:
        logger.warning("正则表达式存在 ReDoS 风险: %s — %s", "; ".join(risks), pattern[:80])
        return None

    try:
        return re.compile(pattern)
    except re.error as e:
        logger.warning("正则表达式编译失败: %s", e)
        return None


# ──────────────────────────────────────────────
# Context JSON Schema 验证
# ──────────────────────────────────────────────

# 当前支持的 schema 版本
_CONTEXT_SCHEMA_VERSION = "1.1.0"

# AnnotatedLine id 格式: V001 / S001 / A001
_LINE_ID_RE = re.compile(r"^[VSA]\d{3,}$")
# slug 格式：复用 constants.SLUG_RE 这一唯一真源。
# 此前这里另写了一条 ^[a-z0-9]+(-[a-z0-9]+)*$，与 SLUG_RE（^[a-z0-9][-a-z0-9]*$）
# 判定不一致：validate_slug 放行的 "w-" / "a--b" 会被本函数判成非法，
# 于是 pipeline 认可的 slug 刚写进 context.json 就被自己的 schema 校验报错。
_SLUG_FORMAT_RE = SLUG_RE


class SchemaValidationError(Exception):
    """context.json schema 验证错误"""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__(f"schema 验证失败 ({len(errors)} 项): " + "; ".join(errors[:5]))


def validate_context(data: dict, strict: bool = False) -> list[str]:
    """验证 context.json 数据是否符合 schema。

    不依赖外部库（如 jsonschema），使用纯 Python 手写校验，
    确保零依赖约束不变。

    Args:
        data: context.json 反序列化后的 dict
        strict: 严格模式 — 警告也视为错误

    Returns:
        错误列表（空列表 = 通过）
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(data, dict):
        return ["context.json 顶层应为对象（dict）"]

    # --- 顶层必填字段 ---
    for field in ("character", "slug", "annotated_lines", "stats"):
        if field not in data:
            errors.append(f"缺少必填字段: {field}")

    # --- schema_version ---
    if "schema_version" not in data:
        warnings.append("缺少 schema_version 字段，建议添加以支持版本化校验")
    elif not isinstance(data["schema_version"], str) or not re.fullmatch(r"\d+\.\d+\.\d+", data["schema_version"]):
        errors.append(f"schema_version 格式无效: {data['schema_version']!r}，应为 x.y.z")
    elif data["schema_version"] != _CONTEXT_SCHEMA_VERSION:
        warnings.append(
            f"schema_version={data['schema_version']} != 当前版本 {_CONTEXT_SCHEMA_VERSION}，可能存在不兼容"
        )

    # --- character 类型与非空 ---
    if "character" in data:
        character = data["character"]
        if not isinstance(character, str) or not character.strip():
            errors.append("character 应为非空字符串")

    # --- slug 类型与格式 ---
    if "slug" in data:
        slug = data["slug"]
        if not isinstance(slug, str) or not _SLUG_FORMAT_RE.fullmatch(slug):
            errors.append(f"slug 格式无效: {slug!r}，应为非空小写字母数字+连字符")

    # --- annotated_lines ---
    lines = data.get("annotated_lines", [])
    if "annotated_lines" in data and not isinstance(lines, list):
        errors.append("annotated_lines 应为数组")
    elif isinstance(lines, list):
        valid_sources = {"voice", "story", "archive"}
        for i, line in enumerate(lines):
            if not isinstance(line, dict):
                errors.append(f"annotated_lines[{i}] 应为对象")
                continue

            # 必填字段
            for field in ("id", "text", "source", "context"):
                if field not in line:
                    errors.append(f"annotated_lines[{i}] 缺少必填字段: {field}")

            # id 格式（必须为字符串）
            if "id" in line:
                line_id = line["id"]
                if not isinstance(line_id, str) or not _LINE_ID_RE.match(line_id):
                    errors.append(f"annotated_lines[{i}].id 格式无效: {line_id!r}，应如 V000/S000/A000")

            # text 类型
            if "text" in line and not isinstance(line["text"], str):
                errors.append(f"annotated_lines[{i}].text 应为字符串")

            # source 枚举
            if "source" in line:
                source = line["source"]
                if not isinstance(source, str) or source not in valid_sources:
                    errors.append(f"annotated_lines[{i}].source={source!r} 不在有效值 {valid_sources} 中")

            # context 必填且为 dict
            if "context" in line:
                ctx = line["context"]
                if not isinstance(ctx, dict):
                    errors.append(f"annotated_lines[{i}].context 应为对象")
                else:
                    if "phase" not in ctx:
                        errors.append(f"annotated_lines[{i}].context 缺少必填字段: phase")
                    elif not isinstance(ctx["phase"], str) or not ctx["phase"]:
                        errors.append(f"annotated_lines[{i}].context.phase 应为非空字符串")
                    confidence = ctx.get("phase_confidence")
                    if confidence is not None and confidence not in ("high", "medium", "low", "unknown"):
                        errors.append(
                            f"annotated_lines[{i}].context.phase_confidence={confidence!r} "
                            "不在 high/medium/low/unknown 中"
                        )
                    scope = ctx.get("phase_scope")
                    if scope is not None and scope not in ("line", "corpus", "prior"):
                        errors.append(f"annotated_lines[{i}].context.phase_scope={scope!r} 不在 line/corpus/prior 中")
                    for opt_str in ("scene", "preceding_event", "situation_type", "phase_source"):
                        if opt_str in ctx and not isinstance(ctx[opt_str], str):
                            errors.append(f"annotated_lines[{i}].context.{opt_str} 应为字符串")
                    if (
                        "interlocutor" in ctx
                        and ctx["interlocutor"] is not None
                        and not isinstance(ctx["interlocutor"], str)
                    ):
                        errors.append(f"annotated_lines[{i}].context.interlocutor 应为字符串或 null")

            # narration 若存在必须是字符串数组
            narration = line.get("narration")
            if narration is not None and (
                not isinstance(narration, list) or any(not isinstance(n, str) for n in narration)
            ):
                errors.append(f"annotated_lines[{i}].narration 应为字符串数组")

            # speech_acts：必须是对象数组（每项含字符串 type）
            speech_acts = line.get("speech_acts")
            if speech_acts is not None:
                if not isinstance(speech_acts, list):
                    errors.append(f"annotated_lines[{i}].speech_acts 应为数组")
                else:
                    for j, act in enumerate(speech_acts):
                        if not isinstance(act, dict) or not isinstance(act.get("type"), str) or not act["type"]:
                            errors.append(f"annotated_lines[{i}].speech_acts[{j}] 应为含非空字符串 type 的对象")
                            break

            emotion = line.get("emotion")
            if emotion is not None and not isinstance(emotion, dict):
                errors.append(f"annotated_lines[{i}].emotion 应为对象")

    # --- stats ---
    if "stats" in data and not isinstance(data.get("stats"), dict):
        errors.append("stats 应为对象")
    stats = data.get("stats")
    if isinstance(stats, dict):
        for field in ("total_lines", "source_distribution", "phase_distribution"):
            if field not in stats:
                errors.append(f"stats 缺少必填字段: {field}")

        total = stats.get("total_lines")
        if "total_lines" in stats and (isinstance(total, bool) or not isinstance(total, int) or total < 0):
            errors.append(f"stats.total_lines 应为非负整数: {total!r}")
        elif isinstance(total, int) and isinstance(lines, list) and total != len(lines):
            warnings.append(f"stats.total_lines={total} != annotated_lines 实际长度 {len(lines)}")

        for dist_key in (
            "source_distribution",
            "phase_distribution",
            "situation_distribution",
            "interlocutor_distribution",
        ):
            dist = stats.get(dist_key)
            if dist is not None and (
                not isinstance(dist, dict) or any(isinstance(v, bool) or not isinstance(v, int) for v in dist.values())
            ):
                errors.append(f"stats.{dist_key} 应为整数计数字典")

    # --- timeline（若存在）---
    timeline = data.get("timeline")
    if timeline is not None:
        if not isinstance(timeline, list):
            errors.append("timeline 应为数组")
        else:
            for i, item in enumerate(timeline):
                if not isinstance(item, dict):
                    errors.append(f"timeline[{i}] 应为对象")
                    continue
                if not isinstance(item.get("id"), str) or not item["id"]:
                    errors.append(f"timeline[{i}].id 应为非空字符串")
                if not isinstance(item.get("label"), str):
                    errors.append(f"timeline[{i}].label 应为字符串")

    # --- phase_profile（若存在）---
    profile = data.get("phase_profile")
    if profile is not None:
        if not isinstance(profile, dict):
            errors.append("phase_profile 应为对象或 null")
        else:
            if "confidence" in profile and profile["confidence"] not in ("high", "medium", "low"):
                errors.append(f"phase_profile.confidence={profile['confidence']!r} 不在 high/medium/low 中")
            if "scope" in profile and profile["scope"] not in ("corpus", "prior"):
                errors.append(f"phase_profile.scope={profile['scope']!r} 不在 corpus/prior 中")

    return errors + warnings if strict else errors


def validate_context_file(path: str | Path, strict: bool = False) -> list[str]:
    """从文件加载并验证 context.json。

    Args:
        path: context.json 文件路径
        strict: 严格模式

    Returns:
        错误列表
    """
    filepath = Path(path)
    if not filepath.exists():
        return [f"context.json 文件不存在: {filepath}"]

    try:
        data = json.loads(read_text_utf8(filepath))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        return [f"context.json 解析失败: {e}"]

    if not isinstance(data, dict):
        return ["context.json 顶层应为对象"]

    return validate_context(data, strict=strict)
