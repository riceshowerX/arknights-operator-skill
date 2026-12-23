#!/usr/bin/env python3
"""
蒸馏流水线编排器 —— 一键执行全流程角色蒸馏

将原本需要手动依次执行的 11 个工具串联为自动化流水线。

支持两种执行模式：
  - subprocess 模式（默认）：每个工具在独立进程中运行，隔离性好
  - function 模式：直接调用 Python 函数，共享进程，便于单元测试和调试

用法：
    # 一键蒸馏（从 PRTS 数据到最终 Skill 文件）
    python3 pipeline.py --name 特蕾西娅 --step full

    # 分步执行
    python3 pipeline.py --name 特蕾西娅 --step fetch    # 仅获取 PRTS 数据
    python3 pipeline.py --name 特蕾西娅 --step analyze  # 仅分析
    python3 pipeline.py --name 特蕾西娅 --step write    # 仅写入 Skill

    # 使用函数调用模式（同进程，便于调试和测试）
    python3 pipeline.py --name 特蕾西娅 --step full --mode function

    # 指定输出目录
    python3 pipeline.py --name 特蕾西娅 --step full --output-dir ./my_operators

    # 跳过 PRTS 请求（使用已有数据）
    python3 pipeline.py --name 特蕾西娅 --step full --skip-fetch

步骤说明：
    1. fetch:    game_data_parser → story_extractor → 获取原始数据
    2. annotate: context_annotator → 语境化标注
    3. analyze:  phase_inferrer → speech_act_analyzer → dialogue_fingerprint
                → relationship_graph → temporal_slicer → canon_checker
                → persona_validator
    4. write:    skill_writer → 生成最终 Skill 文件

编程接口：
    from pipeline import PipelineRunner, PipelineConfig

    config = PipelineConfig(name="特蕾西娅", mode="function")
    runner = PipelineRunner(config)
    runner.run_full()
"""

import argparse
import importlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 确保 tools 目录在 import 路径中
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import assets
import cli
from artifacts import ANALYZE_TOOLS, ARTIFACT, STEP_ARTIFACTS, TOOL_LABELS
from shared_utils import load_json_safe, setup_logging, validate_slug

logger = setup_logging("pipeline")

# 工具目录
TOOLS_DIR = Path(__file__).parent

# 执行模式常量
MODE_SUBPROCESS = "subprocess"
MODE_FUNCTION = "function"

# 单个工具子进程的默认超时（秒）。默认值取宽松值，避免长任务被误杀；
# 可通过 PipelineConfig(tool_timeout=...) 覆盖。
DEFAULT_TOOL_TIMEOUT = 1800


# ──────────────────────────────────────────────
# 执行模式：subprocess（原有逻辑）
# ──────────────────────────────────────────────


def run_tool_subprocess(
    tool_name: str,
    args: list[str],
    description: str = "",
    timeout: int = DEFAULT_TOOL_TIMEOUT,
    interactive: bool = False,
) -> bool:
    """以子进程方式运行一个工具脚本

    Args:
        tool_name: 工具脚本名（不含 .py）
        args: 命令行参数列表
        description: 步骤描述
        timeout: 超时秒数（超时视为该步骤失败）
        interactive: 是否把 stdin/stdout/stderr 直通给用户。--interactive
            复核要看到提示并当场输入，捕获输出会让 prompt 被吞掉

    Returns:
        是否成功
    """
    if description:
        logger.info("=" * 60)
        logger.info("步骤: %s", description)
        logger.info("=" * 60)

    # 防路径穿越：tool_name 只允许模块名字符，禁止 ../ 拼接执行任意脚本
    if not tool_name or not re.fullmatch(r"[A-Za-z0-9_]+", tool_name):
        logger.error("非法工具模块名（拒绝路径穿越）: %r", tool_name)
        return False
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        logger.error("非法子进程超时时间: %r", timeout)
        return False
    script_path = (TOOLS_DIR / f"{tool_name}.py").resolve()
    if not script_path.is_relative_to(TOOLS_DIR.resolve()) or not script_path.is_file():
        logger.error("工具脚本不存在或越界: %s", script_path)
        return False

    cmd = [sys.executable, str(script_path)] + args
    logger.info("执行: %s", " ".join(cmd))

    start = time.time()
    try:
        # encoding/errors 显式指定：子进程输出在 GBK 控制台下不再解码崩溃
        result = subprocess.run(
            cmd,
            capture_output=not interactive,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start
        logger.error("超时 (%.1fs > %ss): %s", elapsed, timeout, tool_name)
        return False
    except OSError as e:
        elapsed = time.time() - start
        logger.error("启动失败 (%.1fs): %s — %s", elapsed, tool_name, e)
        return False

    elapsed = time.time() - start

    if result.returncode != 0:
        logger.error("失败 (%.1fs, exit=%s): %s", elapsed, result.returncode, tool_name)
        if result.stderr:
            logger.error("stderr:\n%s", result.stderr[-2000:])
        if result.stdout:
            # 多数工具把结构化错误 JSON 输出到 stdout，非零退出时一并附尾部便于定位
            logger.error("stdout:\n%s", result.stdout[-2000:])
        return False

    logger.info("完成 (%.1fs): %s", elapsed, tool_name)
    if result.stdout:
        # 只打印前 200 字符
        preview = result.stdout[:200].replace("\n", " ")
        logger.info("输出: %s...", preview)
    return True


# ──────────────────────────────────────────────
# 执行模式：function（新增）
# ──────────────────────────────────────────────


def run_tool_function(tool_name: str, args: list[str], description: str = "") -> bool:
    """以函数调用方式运行一个工具（同进程内执行）

    通过临时替换 sys.argv 来复用各工具的 main() 入口函数，
    避免为每个工具单独封装函数接口。

    Args:
        tool_name: 工具脚本名（不含 .py）
        args: 命令行参数列表
        description: 步骤描述

    Returns:
        是否成功
    """
    if description:
        logger.info("=" * 60)
        logger.info("步骤: %s", description)
        logger.info("=" * 60)

    if not tool_name or not re.fullmatch(r"[A-Za-z0-9_]+", tool_name):
        logger.error("非法工具模块名（拒绝任意模块导入）: %r", tool_name)
        return False

    logger.info("调用: %s.main(%s)", tool_name, " ".join(args))

    start = time.time()
    # 持锁保护 import 与 sys.argv 替换，防止并发 function 调用互相覆盖 sys.argv
    with _mode_lock:
        try:
            module = importlib.import_module(tool_name)
            if not hasattr(module, "main"):
                logger.error("模块 %s 没有 main() 函数", tool_name)
                return False

            old_argv = sys.argv
            sys.argv = [tool_name] + list(args)
            try:
                module.main()
            finally:
                sys.argv = old_argv

            elapsed = time.time() - start
            logger.info("完成 (%.1fs): %s (function mode)", elapsed, tool_name)
            return True

        except SystemExit as e:
            elapsed = time.time() - start
            # sys.exit() / sys.exit(None) / sys.exit(0) 均表示成功退出；非 0 为失败
            if e.code is None or e.code == 0:
                logger.info("完成 (%.1fs): %s (function mode, exit 0)", elapsed, tool_name)
                return True
            logger.error("失败 (%.1fs): %s (exit code %s)", elapsed, tool_name, e.code)
            return False

        except Exception as e:
            elapsed = time.time() - start
            logger.error("失败 (%.1fs): %s — %s: %s", elapsed, tool_name, type(e).__name__, e)
            return False


# ──────────────────────────────────────────────
# 统一调度接口
# ──────────────────────────────────────────────


# 当前执行模式（全局状态，供 step_* 函数使用）
_current_mode: str = MODE_SUBPROCESS

# 当前子进程超时（由 PipelineRunner 依据 PipelineConfig.tool_timeout 设置）
_current_timeout: int = DEFAULT_TOOL_TIMEOUT

# 保护 _current_mode / _current_timeout 的「临时切换 → 调用 → 恢复」临界区，
# 让多个 PipelineRunner 实例（含多线程）互不干扰
_mode_lock = threading.RLock()


def run_tool(tool_name: str, args: list[str], description: str = "", interactive: bool = False) -> bool:
    """运行一个工具脚本（根据当前模式选择执行方式）

    Args:
        tool_name: 工具脚本名（不含 .py）
        args: 命令行参数列表
        description: 步骤描述
        interactive: 交互模式（stdin/stdout 直通，供 --interactive 复核使用）

    Returns:
        是否成功
    """
    if _current_mode == MODE_FUNCTION:
        return run_tool_function(tool_name, args, description)
    return run_tool_subprocess(tool_name, args, description, timeout=_current_timeout, interactive=interactive)


# ──────────────────────────────────────────────
# 管线配置
# ──────────────────────────────────────────────


@dataclass
class PipelineConfig:
    """管线运行配置"""

    name: str  # 角色中文名
    slug: str = ""  # 角色 slug（留空则自动生成）
    output_dir: str = ""  # 输出目录（留空则默认 operators/<slug>）
    mode: str = MODE_SUBPROCESS  # 执行模式: subprocess / function
    skip_fetch: bool = False  # 跳过 PRTS 数据获取
    chapters: list[str] = field(default_factory=list)  # 手动指定的章节
    discover: str | None = None  # 自动发现的页面前缀
    resume: bool = False  # 断点续传
    dry_run: bool = False  # 仅打印计划
    strict: bool = False  # 严格模式：降级 warning 视为失败
    tool_timeout: int = DEFAULT_TOOL_TIMEOUT  # 单工具子进程超时（秒）
    semantic: bool = False  # 话语行为语义兜底（默认关闭，精度有限）
    interactive: bool = False  # 标注后逐条人工复核时期（只用行级/语料级低置信行）
    allow_incomplete: bool = False  # 允许 run_full 在缺 knowledge.md/persona.md 时以「仅骨架」状态返回成功
    slug_explicit: bool = field(default=False, init=False)  # 调用方是否显式传入了 slug

    def __post_init__(self) -> None:
        self.slug_explicit = bool(str(self.slug or "").strip())
        self.name = str(self.name or "").strip()
        if self.mode not in (MODE_SUBPROCESS, MODE_FUNCTION):
            raise ValueError(f"不支持的执行模式: {self.mode}，可选: {MODE_SUBPROCESS}, {MODE_FUNCTION}")
        if (
            not isinstance(self.tool_timeout, (int, float))
            or isinstance(self.tool_timeout, bool)
            or self.tool_timeout <= 0
        ):
            raise ValueError(f"tool_timeout 必须为正数，收到 {self.tool_timeout!r}")

        if not self.slug:
            if self.name:
                try:
                    from game_data_parser import to_slug

                    self.slug = to_slug(self.name)
                except ImportError:
                    # game_data_parser 不可用时降级为简单 slug
                    self.slug = self.name.lower().replace(" ", "-")
            else:
                # 兼容接口（step_analyze/step_validate）只传 output_dir、不传角色名：
                # 用输出目录末级名作 slug，避免对空名字调用 to_slug("") 触发
                # 「fallback op-da39a3ee」的错误日志。
                candidate = Path(self.output_dir).name.lower() if self.output_dir else ""
                candidate = re.sub(r"[^a-z0-9-]+", "-", candidate).strip("-")
                self.slug = candidate or "operator"

        # 必须接住 validate_slug 的返回值（内部会 strip），否则 " w " 后续路径拼接仍带空格
        self.slug = validate_slug(str(self.slug))

        if not self.output_dir:
            # 默认输出到项目根的 operators/<slug>（不再依赖 CWD）
            self.output_dir = str(assets.default_base_dir() / self.slug)


# ──────────────────────────────────────────────
# 管线运行器
# ──────────────────────────────────────────────


# 每个步骤的中间产物文件（用于 --resume 检测）
# 唯一来源：artifacts.STEP_ARTIFACTS（见 tools/artifacts.py）
_STEP_ARTIFACTS: dict[str, list[str]] = STEP_ARTIFACTS


def _operator_identity(output_dir: str) -> tuple[str, str]:
    """读取 operator_data.json 的 (name_zh, slug)；不可用时返回空串。

    用于拦截「输出目录里躺着别的角色数据」这类错配：--resume 只看文件
    是否存在，若不比对身份，会把 A 的语料当成 B 的档案继续跑完。
    """
    data = load_json_safe(Path(output_dir) / ARTIFACT.OPERATOR_DATA)
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("name_zh") or data.get("name") or ""), str(data.get("slug") or "")


def _is_valid_dict_artifact(path: Path) -> bool:
    """文件存在、非空且解析为非空 JSON dict（损坏 JSON、null、[]、{} 一律判未完成）"""
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
    except OSError:
        return False
    data = load_json_safe(path)
    return isinstance(data, dict) and bool(data)


def _safe_count(val: Any) -> int:
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _extract_pv_score(pv_d: dict) -> float | None:
    """提取有限的 Persona 一致性总分（overall_score 缺失/None 时回退 score），异常返回 None。"""
    if not isinstance(pv_d, dict) or pv_d.get("error"):
        return None
    raw = pv_d.get("overall_score")
    if raw is None:
        raw = pv_d.get("score")
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def _report_list_or_summary_count(report: dict, summary: dict, list_key: str, summary_key: str) -> int:
    raw_list = report.get(list_key)
    if isinstance(raw_list, list):
        return len(raw_list)
    return _safe_count(summary.get(summary_key, 0))


def _report_stale_against_drafts(out: Path, report_name: str) -> bool:
    """正文（knowledge.md / persona.md）比校验报告更新超过 1 秒视为报告过期（容差同 --resume 判据）。"""
    report_path = out / report_name
    if not report_path.is_file():
        return False
    try:
        report_mtime = report_path.stat().st_mtime
    except OSError:
        return True
    for md_name in ("knowledge.md", "persona.md"):
        md_path = out / md_name
        try:
            if md_path.is_file() and md_path.stat().st_size > 0 and report_mtime + 1.0 < md_path.stat().st_mtime:
                return True
        except OSError:
            continue
    return False


def _collect_validation_problems(out: Path) -> tuple[list[str], dict[str, Any]]:
    """集中判定角色目录的校验问题（供状态报告与 run_full 收尾共用同一口径）。

    口径与 ``canon_checker --strict``、``persona_validator --strict``（>=60 分、非 error）对齐，
    额外防御：报告文件缺失、JSON 损坏、分数 NaN/缺失，以及正文在校验后被改动导致报告过期。
    """
    problems: list[str] = []

    pv_path = out / ARTIFACT.PERSONA_VALIDATION
    pv_raw = load_json_safe(pv_path)
    pv_d = pv_raw if isinstance(pv_raw, dict) and pv_raw else {}
    has_pv_report = bool(pv_d)
    pv_score = _extract_pv_score(pv_d) if pv_d else None
    if not pv_path.is_file() or not has_pv_report:
        problems.append("缺少有效的 persona_validation.json（尚未完成 Persona 一致性验证）")
    else:
        if pv_d.get("error"):
            problems.append("persona_validation.json 记录了校验错误（error）")
        elif pv_score is None:
            problems.append("Persona 一致性总分缺失或不是有限数值（存在 NaN/脏值）")
        elif pv_score < 60.0:
            problems.append(f"Persona 一致性总分 {pv_score:.1f} < 60（D 级，严重不一致）")
    if _report_stale_against_drafts(out, ARTIFACT.PERSONA_VALIDATION):
        problems.append("persona.md 或 knowledge.md 在 Persona 校验后被修改，报告已过期需重跑校验")

    canon_path = out / ARTIFACT.VALIDATION
    canon_raw = load_json_safe(canon_path)
    canon_d = canon_raw if isinstance(canon_raw, dict) and canon_raw else {}
    has_canon_report = bool(canon_d)
    canon_summary = canon_d.get("summary")
    canon_summary_d = canon_summary if isinstance(canon_summary, dict) else {}
    canon_conflicted = _safe_count(canon_summary_d.get("conflicted", 0))
    if not canon_path.is_file() or not has_canon_report:
        problems.append("缺少有效的 validation.json（尚未完成设定交叉验证）")
    else:
        if canon_conflicted > 0:
            problems.append(f"存在 {canon_conflicted} 项跨来源设定冲突（conflicted）")
        mis_n = _report_list_or_summary_count(
            canon_d, canon_summary_d, "misconception_warnings", "misconception_warnings"
        )
        if mis_n > 0:
            problems.append(f"存在 {mis_n} 条误区警告（misconception_warnings）")
        gen_n = _report_list_or_summary_count(canon_d, canon_summary_d, "generic_pattern_warnings", "generic_warnings")
        if gen_n > 0:
            problems.append(f"存在 {gen_n} 条通用误解警告（generic_pattern_warnings）")
        issues = canon_d.get("character_consistency_issues")
        err_cons_n = (
            sum(1 for iss in issues if isinstance(iss, dict) and iss.get("severity") == "error")
            if isinstance(issues, list)
            else 0
        )
        if err_cons_n > 0:
            problems.append(f"存在 {err_cons_n} 处角色一致性问题（severity=error）")
    if _report_stale_against_drafts(out, ARTIFACT.VALIDATION):
        problems.append("knowledge.md 或 persona.md 在设定交叉验证后被修改，validation.json 已过期需重跑")

    info = {
        "has_persona_report": has_pv_report,
        "persona_score": pv_score,
        "persona_grade": pv_d.get("grade") if isinstance(pv_d.get("grade"), str) else None,
        "has_canon_report": has_canon_report,
        "canon_conflicted": canon_conflicted,
        "problems": problems,
    }
    return problems, info


def _step_completed(output_dir: str, step_name: str, slug: str = "") -> bool:
    """检查步骤的中间产物是否已完成且有效（用于 --resume）

    不只看文件大小：JSON 产物必须能解析为非空 dict；
    annotate 还要求 context.json 含 annotated_lines、slug 与本次一致，
    且不早于本次输入（operator_data.json / story_data.json）的修改时间。

    Args:
        output_dir: 输出目录
        step_name: 步骤名
        slug: 本次任务的 slug；给出时校验产物归属
    """
    artifacts = _STEP_ARTIFACTS.get(step_name, [])
    if not artifacts:
        return False

    out = Path(output_dir)
    for name in artifacts:
        p = out / name
        if not p.is_file():
            return False
        if name.endswith(".json") and not _is_valid_dict_artifact(p):
            logger.warning("%s 不是有效的非空 JSON 对象，--resume 不跳过 %s", p, step_name)
            return False
        try:
            if p.stat().st_size == 0:
                return False
        except OSError:
            return False

    if step_name == "fetch":
        op = load_json_safe(out / ARTIFACT.OPERATOR_DATA)
        if not isinstance(op, dict) or op.get("error"):
            return False
        if slug and op.get("slug") and str(op.get("slug")) != slug:
            logger.warning("operator_data.json slug=%s 与本次 %s 不一致，--resume 重跑 fetch", op.get("slug"), slug)
            return False

    if step_name == "annotate":
        ctx_path = out / ARTIFACT.CONTEXT
        context = load_json_safe(ctx_path)
        if not isinstance(context, dict) or not isinstance(context.get("annotated_lines"), list):
            return False
        context_slug = str(context.get("slug") or "")
        if slug and context_slug and context_slug != slug:
            logger.warning(
                "context.json 属于 %s（slug=%s），与本次 %s 不一致，--resume 不跳过 annotate",
                context.get("character", "?"),
                context_slug,
                slug,
            )
            return False
        # 新鲜度：context.json 若早于重新抓取的原始数据，说明是旧上下文，应重新标注
        try:
            ctx_mtime = ctx_path.stat().st_mtime
            for up_name in (ARTIFACT.OPERATOR_DATA, ARTIFACT.STORY):
                up = out / up_name
                if up.is_file() and up.stat().st_mtime > ctx_mtime + 1.0:
                    logger.warning("%s 晚于 context.json 修改时间，--resume 不跳过 annotate", up_name)
                    return False
        except OSError:
            return False

    return True


class PipelineRunner:
    """管线运行器 —— 管理蒸馏管线的执行流程

    用法:
        config = PipelineConfig(name="特蕾西娅", mode="function")
        runner = PipelineRunner(config)
        success = runner.run_step("fetch")
        success = runner.run_full()
    """

    def __init__(self, config: PipelineConfig) -> None:
        self.config = config
        self.missing_deliverables: list[str] = []
        # 宏观运行状态：init / dry_run / failed / awaiting_draft / skeleton_only / completed
        self.status: str = "init"
        self._set_mode(config.mode)

    def _set_mode(self, mode: str) -> None:
        """设置执行模式与子进程超时

        仍会同步模块级 ``_current_mode`` / ``_current_timeout``，以兼容
        「直接调用模块级 ``run_tool``」的外部代码；但本 runner 自己的各 step
        一律通过 :meth:`_run_tool` **显式传入**自身配置，不读全局值 ——
        否则构造第二个 runner 会静默改掉第一个 runner 的行为（实测：
        先建 function 模式的 A、再建 subprocess 模式的 B，A 随后按 subprocess 执行）。
        """
        global _current_mode, _current_timeout
        if mode not in (MODE_SUBPROCESS, MODE_FUNCTION):
            raise ValueError(f"不支持的执行模式: {mode}，可选: {MODE_SUBPROCESS}, {MODE_FUNCTION}")
        with _mode_lock:
            _current_mode = mode
            _current_timeout = self.config.tool_timeout

    @contextmanager
    def _offline_scope(self):
        """skip_fetch=True 期间在当前进程临时启用离线短路，退出后恢复原环境变量

        既覆盖 function 模式下的同进程辅助查询（如 PRTS 分类/时期推断），
        也通过子进程继承环境变量覆盖 subprocess 模式；不会像旧 main() 那样
        永久污染整个进程的环境变量（也不会误改外部直接调用 API 时的环境）。
        """
        if not self.config.skip_fetch:
            yield
            return
        prev = os.environ.get("ARKNIGHTS_OFFLINE")
        os.environ["ARKNIGHTS_OFFLINE"] = "1"
        try:
            yield
        finally:
            if prev is None:
                os.environ.pop("ARKNIGHTS_OFFLINE", None)
            else:
                os.environ["ARKNIGHTS_OFFLINE"] = prev

    def _run_tool(self, tool_name: str, args: list[str], description: str = "", interactive: bool = False) -> bool:
        """以**本 runner 自己的**模式/超时运行工具。

        模块级 ``run_tool`` 读 ``_current_mode`` / ``_current_timeout``，而这两个
        全局量会被**任何** ``PipelineRunner.__init__`` 覆盖 —— 先建 function 模式的
        A、再建 subprocess 模式的 B，A 之后就会按 subprocess 执行。

        这里在调用前后把全局量临时切到本 runner 的配置并加锁，调用签名保持
        ``run_tool(tool_name, args, description, interactive)`` 不变，因此既有
        monkeypatch（测试替身）与外部调用方都不受影响；调用结束后恢复原值，
        其他 runner 的状态不会被改写。
        """
        global _current_mode, _current_timeout
        with _mode_lock:
            saved_mode, saved_timeout = _current_mode, _current_timeout
            _current_mode = self.config.mode
            _current_timeout = self.config.tool_timeout
            try:
                # interactive 必须以关键字传入：与原调用点一致，
                # 兼容只接受 3 个位置参数的测试替身 / 外部 monkeypatch
                return run_tool(tool_name, args, description, interactive=interactive)
            finally:
                _current_mode, _current_timeout = saved_mode, saved_timeout

    def run_step(self, step_name: str) -> bool:
        """执行指定步骤

        Args:
            step_name: 步骤名 (fetch / annotate / analyze / validate / write)

        Returns:
            是否成功
        """
        step_map = {
            "fetch": self.step_fetch,
            "annotate": self.step_annotate,
            "analyze": self.step_analyze,
            "validate": self.step_validate,
            "write": self.step_write,
        }
        fn = step_map.get(step_name)
        if fn is None:
            logger.error("未知步骤: %s", step_name)
            return False
        with self._offline_scope():
            return fn()

    def run_full(self) -> bool:
        """执行完整管线

        Python API 布尔契约保持精确：`True` 表示成品齐备（或显式 ``allow_incomplete=True``
        的骨架交付），`False` 表示步骤失败或仍缺 AI 撰写的 `knowledge.md` / `persona.md`。
        具体宏观原因请读 ``self.status``：
          - ``completed`` / ``skeleton_only`` / ``dry_run``：正常完成对应交付形态；
          - ``awaiting_draft``：工具链与骨架已就绪，正等人机协作的下一步（AI 撰写正文）——
            这是正常交接状态而非程序故障（CLI 非严格模式下因此返回退出码 0，``--strict`` 返回 1）；
          - ``failed``：工具链步骤或严格校验失败。
        """
        cfg = self.config

        logger.info("蒸馏流水线启动")
        logger.info("  角色: %s", cfg.name)
        logger.info("  slug: %s", cfg.slug)
        logger.info("  输出: %s", cfg.output_dir)
        logger.info("  模式: %s", cfg.mode)
        if cfg.strict:
            logger.info("  严格模式: 已启用（降级与未完成交付将视为失败）")

        if cfg.dry_run:
            logger.info("（dry-run 模式，不执行实际操作）")
            self.status = "dry_run"
            return True

        try:
            Path(cfg.output_dir).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("无法创建输出目录 %s: %s", cfg.output_dir, exc)
            self.status = "failed"
            return False

        self._align_implicit_slug()
        with self._offline_scope():
            step_order = ["fetch", "annotate", "analyze", "validate", "write"]
            for step_name in step_order:
                # 交互复核模式：即使 --resume 也不跳过 annotate（用户要求当场逐条复核）
                if (
                    cfg.resume
                    and not (step_name == "annotate" and cfg.interactive)
                    and _step_completed(cfg.output_dir, step_name, cfg.slug)
                ):
                    logger.info("跳过已完成的步骤: %s（--resume）", step_name)
                    continue
                if not self.run_step(step_name):
                    logger.error("流水线在 '%s' 步骤失败", step_name)
                    self.status = "failed"
                    return False

        # 无论 write 步骤本轮是执行了还是被 --resume 跳过（AI 补完正文后 write 会被判已完成），
        # 收尾都统一刷新派生产物：证据简报 agent_brief.md 与 SKILL.md 的核心底线速览。
        self._refresh_derived_outputs()

        missing = list(self.missing_deliverables)
        if missing and not cfg.allow_incomplete:
            self.status = "awaiting_draft"
            brief_path = Path(cfg.output_dir) / "agent_brief.md"
            logger.warning(
                "【交接状态 awaiting_draft】工具链量化产物与 Skill 骨架已就绪，但 %s 尚未撰写或为 0 字节。\n"
                "  下一步：AI Agent 读取 %s（含写作硬契约、量化约束、原声台词证据库），参考 "
                "tools/_prompts/knowledge_builder.md 与 persona_builder.md 撰写正文，然后放入 %s 后执行：\n"
                "  python3 tools/pipeline.py --name '%s' --output-dir '%s' --resume --strict\n"
                "  （若只想交付骨架预览，请显式加 --allow-incomplete；若要求必须出成品，请加 --strict）",
                "、".join(missing),
                brief_path,
                cfg.output_dir,
                cfg.name,
                cfg.output_dir,
            )
            self._update_meta_delivery("pending_ai_draft", missing)
            return False

        if missing and cfg.allow_incomplete:
            self.status = "skeleton_only"
            self._update_meta_delivery("skeleton_only", missing)
            logger.warning("按 --allow-incomplete 仅以骨架状态结束（仍缺 %s）", "、".join(missing))
            return True

        self.status = "completed"
        val_problems, _ = _collect_validation_problems(Path(cfg.output_dir))
        if val_problems:
            # 非严格模式不阻断 run_full 返回 True / self.status="completed"（遵守布尔契约），
            # 但 meta.delivery_status 必须如实标记 needs_revision，绝不能与 --status 的报告自相矛盾地写成 ready。
            self._update_meta_delivery("needs_revision", [], problems=val_problems)
            logger.warning(
                "正文已齐备，但当前校验报告存在 %d 项待修订问题（meta.delivery_status 已标记为 needs_revision）：%s",
                len(val_problems),
                "；".join(val_problems[:2]),
            )
        else:
            self._update_meta_delivery("ready", [])
            logger.info("流水线完成（knowledge.md 与 persona.md 均已就绪且校验通过）！输出目录: %s", cfg.output_dir)
        return True

    def _refresh_derived_outputs(self) -> None:
        """本地刷新 ``agent_brief.md`` 与工具模板 ``SKILL.md`` 的核心摘要（容错不阻断主流程）。"""
        cfg = self.config
        try:
            import agent_brief
            import skill_writer

            brief_res = agent_brief.build_agent_brief(cfg.slug, output_dir=cfg.output_dir)
            if brief_res.get("ok"):
                logger.info("已生成/更新证据简报: %s", brief_res.get("path"))
            refresh_res = skill_writer.refresh_skill_md_from_artifacts(
                cfg.output_dir,
                cfg.slug,
                cfg.name,
            )
            logger.debug("SKILL.md 同步结果: %s", refresh_res)
        except Exception as exc:  # 派生摘要失败不应推翻已完成的工具链计算
            logger.warning("刷新证据简报或 SKILL.md 摘要时出现异常（已跳过，不影响主产物）: %s", exc)

    def _update_meta_delivery(
        self, delivery_status: str, missing: list[str], problems: list[str] | None = None
    ) -> None:
        """同步 ``meta.json`` 的交付状态字段，避免正文补齐后仍残留 pending 标记。"""
        meta_path = Path(self.config.output_dir) / ARTIFACT.META
        meta = load_json_safe(meta_path)
        if not isinstance(meta, dict):
            return
        old_issues = meta.get("validation_issues") if isinstance(meta.get("validation_issues"), list) else []
        new_issues = list(problems or [])
        if (
            meta.get("delivery_status") == delivery_status
            and list(meta.get("missing_deliverables") or []) == missing
            and old_issues == new_issues
        ):
            return
        meta["delivery_status"] = delivery_status
        if missing:
            meta["missing_deliverables"] = list(missing)
        else:
            meta.pop("missing_deliverables", None)
        if new_issues:
            meta["validation_issues"] = new_issues
        else:
            meta.pop("validation_issues", None)
        try:
            from shared_utils import atomic_write_json

            atomic_write_json(meta_path, meta)
        except OSError as exc:
            logger.warning("写入 meta.json delivery_status 失败: %s", exc)

    # ──────────────────────────────────────────────
    # 各步骤实现
    # ──────────────────────────────────────────────

    def step_fetch(self) -> bool:
        """步骤 1: 获取原始数据"""
        cfg = self.config
        if cfg.skip_fetch:
            logger.info("跳过 fetch 步骤（--skip-fetch）")
            return True

        operator_json = str(Path(cfg.output_dir) / ARTIFACT.OPERATOR_DATA)

        # 1a. 从 PRTS 获取角色数据
        if not self._run_tool(
            "game_data_parser",
            ["--source", "prts", "--name", cfg.name, "--output", operator_json],
            f"获取 {cfg.name} 的 PRTS 数据",
        ):
            return False

        # 防线：子进程/函数退出码为 0 但文件未更新或写入的是 error dict 时也不得继续
        op_data = load_json_safe(Path(operator_json))
        if not isinstance(op_data, dict) or op_data.get("error"):
            logger.error(
                "%s 内容无效（%s），fetch 视为失败，终止后续步骤",
                ARTIFACT.OPERATOR_DATA,
                op_data.get("error") if isinstance(op_data, dict) else "非 JSON 对象或文件不存在",
            )
            return False
        if op_data.get("slug") and str(op_data.get("slug")) != cfg.slug:
            logger.error(
                "抓取后 %s 的 slug=%s 与任务 slug=%s 不一致，拒绝继续（目录残留他人数据）",
                ARTIFACT.OPERATOR_DATA,
                op_data.get("slug"),
                cfg.slug,
            )
            return False

        # 1b. 提取剧情对话
        story_json = str(Path(cfg.output_dir) / ARTIFACT.STORY)
        story_args = ["--character", cfg.name, "--output", story_json]

        if cfg.discover:
            story_args.extend(["--discover", cfg.discover])
            logger.info("使用自动发现模式，前缀: %s", cfg.discover)
        elif cfg.chapters:
            for ch in cfg.chapters:
                story_args.extend(["--chapter", ch])
        else:
            logger.info("未指定章节或发现前缀，跳过剧情提取")
            logger.info("提示: python3 story_extractor.py --discover DM --character %s", cfg.name)
            return True

        if not self._run_tool("story_extractor", story_args, f"提取 {cfg.name} 的剧情对话"):
            if cfg.strict:
                logger.error("剧情提取失败（--strict 模式：视为失败）")
                return False
            logger.warning("剧情提取失败，但不阻断流程")

        return True

    def _align_implicit_slug(self) -> None:
        """续跑时若用户未显式传 ``--slug``，且输出目录已有同中文名角色的 slug，则沿用该 slug。

        解决典型体验问题：第一次 ``--name X --slug custom`` 运行后，第二次只写
        ``--name X --resume``（忘了带自定义 slug），按拼音重新推 slug 会被身份防线误判为错配。
        仅当中文角色名一致（或目录数据尚无名字记录）才对齐；显式传入 slug 或角色名不同仍严格拦截。
        """
        cfg = self.config
        if cfg.slug_explicit:
            return
        out = Path(cfg.output_dir)
        for fname in (ARTIFACT.CONTEXT, ARTIFACT.META, ARTIFACT.OPERATOR_DATA):
            data = load_json_safe(out / fname)
            if not isinstance(data, dict):
                continue
            existing_slug = str(data.get("slug") or "").strip()
            existing_name = str(data.get("character") or data.get("name_zh") or data.get("name") or "").strip()
            if existing_slug and (not existing_name or existing_name == cfg.name):
                try:
                    clean = validate_slug(existing_slug)
                except ValueError:
                    continue
                if clean != cfg.slug:
                    logger.info("沿用输出目录中已有角色 slug：%s（替代自动推导的 %s）", clean, cfg.slug)
                    cfg.slug = clean
                return

    def step_annotate(self) -> bool:
        """步骤 2: 语境化标注

        ``knowledge.md`` 是可选的：存在时用它提取时间线；不存在时照常标注，
        仅 timeline 为空（不再硬编码其他角色的时间线，也不再跳过整步）。
        这样新角色可以先跑 fetch → annotate → analyze 产出量化数据，
        再由 AI Agent 基于量化数据生成 knowledge.md / persona.md。
        """
        cfg = self.config
        self._align_implicit_slug()
        operator_json = str(Path(cfg.output_dir) / ARTIFACT.OPERATOR_DATA)
        knowledge_md = str(Path(cfg.output_dir) / "knowledge.md")
        context_json = str(Path(cfg.output_dir) / ARTIFACT.CONTEXT)

        if not Path(operator_json).is_file():
            # 核心前置数据缺失：无论是否 strict 都失败，否则 annotate 跳过 → analyze 跳过 → 写空壳 Skill 报成功
            logger.error("%s 不存在，无法执行语境标注（核心前置数据缺失）", operator_json)
            return False

        op_obj = load_json_safe(Path(operator_json))
        if not isinstance(op_obj, dict) or op_obj.get("error"):
            logger.error(
                "%s 不是有效的 JSON 对象或包含 error（%s），拒绝继续标注",
                operator_json,
                op_obj.get("error") if isinstance(op_obj, dict) else "损坏",
            )
            return False
        # 本地资料（parse_local_file 无 frontmatter name_zh 时）可能没有 name_zh/slug，
        # 若不补齐会让 context_annotator 产出 character="" 的空名上下文。
        if not str(op_obj.get("name_zh") or op_obj.get("name") or "").strip() and cfg.name:
            op_obj["name_zh"] = cfg.name
            op_obj.setdefault("slug", cfg.slug)
            try:
                from shared_utils import atomic_write_json

                atomic_write_json(operator_json, op_obj)
                logger.info("已为本地 %s 回填角色名 name_zh=%s", operator_json, cfg.name)
            except OSError as exc:
                logger.warning("回填 name_zh 写入失败（不阻断标注）: %s", exc)

        # 身份校验：目录里的原始数据必须是本次角色，否则整份档案会张冠李戴
        data_name, data_slug = _operator_identity(cfg.output_dir)
        if data_slug and data_slug != cfg.slug:
            logger.error(
                "角色数据错配：%s 中 slug=%s（%s），本次任务是 %s（%s）。"
                "请换一个 --output-dir，或删除该目录下的旧产物后重跑。",
                ARTIFACT.OPERATOR_DATA,
                data_slug,
                data_name or "未知",
                cfg.name,
                cfg.slug,
            )
            return False
        if data_name and data_name != cfg.name:
            logger.warning(
                "角色名不一致：数据为 %s，任务为 %s（slug 一致，按数据继续）",
                data_name,
                cfg.name,
            )

        args = [
            "--operator-json",
            operator_json,
            "--output",
            context_json,
        ]
        if Path(knowledge_md).exists():
            args.extend(["--knowledge-md", knowledge_md])
        else:
            builder = assets.prompt_file("knowledge_builder.md")
            # 安装态也能给出真实路径（v3.6.1 起模板随 wheel 分发）；
            # 找不到时给出通用指引而不是一个必然不存在的相对路径
            hint = str(builder) if builder.exists() else "仓库内 tools/_prompts/knowledge_builder.md"
            logger.info(
                "knowledge.md 不存在，不加载时间线（标注继续）。"
                "量化产物生成后，可用 AI Agent 根据 %s 生成 knowledge.md",
                hint,
            )

        # 添加 story JSON（双读：新文件名优先，旧 story.json 兜底并告警）
        story_json = Path(cfg.output_dir) / ARTIFACT.STORY
        if story_json.exists():
            args.extend(["--story-json", str(story_json)])
        else:
            legacy_story_json = Path(cfg.output_dir) / ARTIFACT.STORY_LEGACY
            if legacy_story_json.exists():
                logger.warning(
                    "使用旧文件名 %s（应为 %s），建议重跑 fetch 步骤生成 %s",
                    ARTIFACT.STORY_LEGACY,
                    ARTIFACT.STORY,
                    ARTIFACT.STORY,
                )
                args.extend(["--story-json", str(legacy_story_json)])

        if cfg.interactive:
            args.append("--interactive")
        return self._run_tool("context_annotator", args, f"语境化标注: {cfg.name}", interactive=cfg.interactive)

    def step_analyze(self) -> bool:
        """步骤 3: 分析

        每个分析工具都会把结果落盘到 output_dir（文件名取自 artifacts.ARTIFACT），
        否则下游 data_injector 无法读取（会退化为「数据不可用」）。
        """
        cfg = self.config
        context_json = str(Path(cfg.output_dir) / ARTIFACT.CONTEXT)

        context_obj = load_json_safe(Path(context_json))
        if not isinstance(context_obj, dict):
            logger.error("context.json 不存在或不是有效 JSON 对象，无法执行分析（核心前置数据缺失）: %s", context_json)
            return False

        failed_tools: list[str] = []
        for tool_name, output_args, artifact_name in ANALYZE_TOOLS:
            desc = TOOL_LABELS.get(tool_name, tool_name)
            out_path = Path(cfg.output_dir) / artifact_name
            args = ["--context-json", context_json] + list(output_args) + [str(out_path)]
            # 语义兜底默认关闭；--semantic 时只给话语行为分析器加开关
            if cfg.semantic and tool_name == "speech_act_analyzer":
                args.append("--semantic")

            if not self._run_tool(tool_name, args, desc):
                logger.warning("%s 失败，继续执行后续步骤", desc)
                failed_tools.append(tool_name)
                continue

            # 产物存在性 + 非空 JSON dict 校验（信号：工具退出码为 0 但写入了 null / 空壳）
            out_data = load_json_safe(out_path)
            if not isinstance(out_data, dict) or not out_data or out_data.get("error"):
                logger.error("%s 产物缺失、为空或非有效 JSON 对象: %s", desc, out_path)
                failed_tools.append(tool_name)

        if failed_tools:
            if cfg.strict:
                logger.error("以下分析工具失败（--strict 模式：视为失败）: %s", failed_tools)
                return False
            if len(failed_tools) == len(ANALYZE_TOOLS):
                logger.error("全部 %d 个分析工具均失败，不能视为 analyze 成功", len(failed_tools))
                return False
            logger.warning("以下分析工具未产出有效结果（非严格模式降级继续）: %s", failed_tools)

        return True

    def step_validate(self) -> bool:
        """步骤 3b: 验证

        两个校验工具的输出都会落盘（validation.json / persona_validation.json），
        并且收集它们的返回值：--strict 下任一失败即整步失败。
        """
        cfg = self.config
        persona_md = str(Path(cfg.output_dir) / "persona.md")
        knowledge_md = str(Path(cfg.output_dir) / "knowledge.md")
        context_json = str(Path(cfg.output_dir) / ARTIFACT.CONTEXT)

        results: list[tuple[str, bool]] = []

        # canon_checker: 使用 --sources 交叉验证 knowledge.md 和 persona.md
        sources = [p for p in [knowledge_md, persona_md] if Path(p).is_file()]
        validation_path = Path(cfg.output_dir) / ARTIFACT.VALIDATION
        if sources:
            canon_args = ["--sources"] + sources + ["--output", str(validation_path)]
            if cfg.strict:
                canon_args.append("--strict")
            canon_ok = self._run_tool("canon_checker", canon_args, "设定一致性校验")
            # 同时核对落盘报告内容（不只看子进程退出码），与 canon_checker --strict 口径对齐
            report = load_json_safe(validation_path) if validation_path.is_file() else None
            if not isinstance(report, dict) or report.get("error"):
                logger.error("validation.json 缺失、损坏或包含 error（--strict 下判失败）")
                canon_ok = False
            else:
                summary_raw = report.get("summary")
                summary: dict = summary_raw if isinstance(summary_raw, dict) else {}
                conf_n = _safe_count(summary.get("conflicted", 0))
                mis_n = _report_list_or_summary_count(
                    report, summary, "misconception_warnings", "misconception_warnings"
                )
                gen_n = _report_list_or_summary_count(report, summary, "generic_pattern_warnings", "generic_warnings")
                issues = report.get("character_consistency_issues")
                err_cons_n = (
                    sum(1 for iss in issues if isinstance(iss, dict) and iss.get("severity") == "error")
                    if isinstance(issues, list)
                    else 0
                )
                if conf_n > 0 or mis_n > 0 or gen_n > 0 or err_cons_n > 0:
                    logger.error(
                        "canon_checker 报告存在问题（conflicted=%d, misconception=%d, generic=%d, char_error=%d）",
                        conf_n,
                        mis_n,
                        gen_n,
                        err_cons_n,
                    )
                    canon_ok = False
            results.append(("canon_checker", canon_ok))

        # persona_validator: 使用 --persona + --context-json
        if Path(persona_md).is_file() and Path(context_json).is_file():
            pv_args = [
                "--persona",
                persona_md,
                "--context-json",
                context_json,
                "--output",
                str(Path(cfg.output_dir) / ARTIFACT.PERSONA_VALIDATION),
            ]
            if cfg.strict:
                pv_args.append("--strict")
            pv_ok = self._run_tool("persona_validator", pv_args, "Persona 一致性验证")
            pv_report_path = Path(cfg.output_dir) / ARTIFACT.PERSONA_VALIDATION
            pv_report = load_json_safe(pv_report_path) if pv_report_path.is_file() else None
            if not isinstance(pv_report, dict) or pv_report.get("error"):
                logger.error("persona_validation.json 未生成、缺失有效分数或包含 error")
                pv_ok = False
            else:
                pv_score = _extract_pv_score(pv_report)
                if pv_score is None:
                    logger.error("persona_validation.json 的 overall_score 缺失或不是有限数值")
                    pv_ok = False
                elif pv_score < 60.0:
                    if cfg.strict:
                        logger.error("Persona 一致性总分 %.1f < 60（D 级），严格模式判失败", pv_score)
                        pv_ok = False
                    else:
                        logger.warning("Persona 一致性总分 %.1f 偏低（<60），请注意人工复核", pv_score)
            results.append(("persona_validator", pv_ok))

        failed = [name for name, ok in results if not ok]
        if not results or (cfg.strict and len(results) < 2):
            msg = (
                "严格模式要求 knowledge.md/persona.md 交叉校验与 persona_validator 校验均完整执行，"
                "但当前源文件或 context.json 不完整"
                if cfg.strict and results
                else "没有可验证的源文件（knowledge.md / persona.md 均不存在），校验步骤未执行"
            )
            if cfg.strict:
                logger.error(msg + "（--strict 模式：视为失败）")
                return False
            logger.warning(msg)
            return True
        if failed:
            logger.error("校验工具失败: %s", failed)
            if cfg.strict:
                logger.error("校验失败（--strict 模式：视为失败）")
                return False
            logger.warning("校验失败，但不阻断流程")

        return True

    def step_write(self) -> bool:
        """步骤 4: 写入 Skill 骨架文件

        skill_writer 的 ``--action create`` 只创建默认 meta.json、SKILL.md 模板与目录结构。
        实际的 knowledge.md 和 persona.md 内容由 AI Agent 根据 Prompt 生成（本工具不伪造正文），
        缺失的正文会记录到 ``self.missing_deliverables``，由 :meth:`run_full` 在收尾时判定
        完整流水线是否完成（除非显式配置 ``allow_incomplete=True``）。
        """
        cfg = self.config
        # 写入名以 context.json 的 character 为准：--name 只是任务标签，
        # 真正被蒸馏的角色是 context 里那位，避免手误写成别人
        name = cfg.name
        context = load_json_safe(Path(cfg.output_dir) / ARTIFACT.CONTEXT)
        if isinstance(context, dict):
            context_name = str(context.get("character") or "")
            if context_name and context_name != name:
                logger.warning("写入名以 context.json 为准：%s（--name 传入 %s）", context_name, name)
                name = context_name
        pending_files: list[str] = []
        for fn in ("knowledge.md", "persona.md"):
            p = Path(cfg.output_dir) / fn
            try:
                if not p.is_file() or p.stat().st_size == 0:
                    pending_files.append(fn)
            except OSError:
                pending_files.append(fn)
        self.missing_deliverables = pending_files
        if pending_files:
            logger.warning(
                "待补正文：%s 尚未生成或为 0 字节（write 步骤只建立目录骨架、meta.json 与 SKILL.md 模板，"
                "正文需由 AI Agent 依据量化产物生成后补入）",
                "、".join(pending_files),
            )
        return self._run_tool(
            "skill_writer",
            [
                "--action",
                "create",
                "--slug",
                cfg.slug,
                "--name",
                name,
                # 直接指定完整目录：输出目录末级名不必等于 slug
                "--output-dir",
                cfg.output_dir,
            ],
            f"写入 Skill 文件: {cfg.slug}",
        )


# ──────────────────────────────────────────────
# 兼容旧版 step_* 函数接口（供外部代码直接调用）
# ──────────────────────────────────────────────


def step_fetch(
    name: str,
    output_dir: str,
    skip_fetch: bool = False,
    chapters: list[str] | None = None,
    discover: str | None = None,
    discover_prefix: str | None = None,
) -> bool:
    """步骤 1: 获取原始数据（兼容旧版接口）

    Args:
        name: 角色名
        output_dir: 输出目录
        skip_fetch: 跳过 fetch
        chapters: 手动指定的章节列表
        discover: 自动发现的页面前缀
        discover_prefix: discover 的别名（向后兼容）
    """
    cfg = PipelineConfig(
        name=name,
        output_dir=output_dir,
        skip_fetch=skip_fetch,
        chapters=chapters or [],
        discover=discover or discover_prefix,
    )
    # slug 由 PipelineConfig.__post_init__ 从 name（或 output_dir 末级名）推导并校验；
    # 旧注释称此处「跳过 slug 验证」，与实际行为不符。
    runner = PipelineRunner(cfg)
    return runner.step_fetch()


def step_annotate(name: str, output_dir: str, slug: str) -> bool:
    """步骤 2: 语境化标注（兼容旧版接口）"""
    cfg = PipelineConfig(name=name, slug=slug, output_dir=output_dir)
    runner = PipelineRunner(cfg)
    return runner.step_annotate()


def step_analyze(name: str, output_dir: str) -> bool:
    """步骤 3: 分析（兼容旧版接口）"""
    cfg = PipelineConfig(name="", output_dir=output_dir)
    runner = PipelineRunner(cfg)
    return runner.step_analyze()


def step_validate(name: str, output_dir: str) -> bool:
    """步骤 3b: 验证（兼容旧版接口）"""
    cfg = PipelineConfig(name="", output_dir=output_dir)
    runner = PipelineRunner(cfg)
    return runner.step_validate()


def step_write(name: str, output_dir: str, slug: str) -> bool:
    """步骤 4: 写入 Skill 文件（兼容旧版接口）"""
    cfg = PipelineConfig(name=name, slug=slug, output_dir=output_dir)
    runner = PipelineRunner(cfg)
    return runner.step_write()


# ──────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────


def _nonempty_md(path: Path) -> bool:
    try:
        return path.is_file() and bool(path.read_text(encoding="utf-8", errors="replace").strip())
    except OSError:
        return False


def collect_pipeline_status(output_dir: str, slug: str = "", name: str = "") -> dict[str, Any]:
    """只读收集角色目录的进度、校验摘要与下一步动作（不联网、不写盘）。

    与 CLI ``--status`` / ``--json`` 共用同一份报告结构，供 Agent 或脚本机器读取。
    """
    out = Path(output_dir)
    if not out.is_dir():
        return {
            "status": "not_found",
            "overall_status": "not_found",
            "output_dir": str(out),
            "slug": slug,
            "name": name,
            "error": f"角色目录不存在：{out}",
            "next_action": {
                "action": "run_pipeline",
                "reason": "角色目录尚不存在，请先运行 python3 tools/pipeline.py --name <角色名> 创建。",
            },
        }

    meta = load_json_safe(out / ARTIFACT.META)
    meta_d = meta if isinstance(meta, dict) else {}
    ctx_raw = load_json_safe(out / ARTIFACT.CONTEXT)
    ctx_d = ctx_raw if isinstance(ctx_raw, dict) else {}
    od_raw = load_json_safe(out / ARTIFACT.OPERATOR_DATA)
    od_d = od_raw if isinstance(od_raw, dict) else {}

    resolved_name = (
        str(name or "").strip()
        or str(meta_d.get("name") or "").strip()
        or str(ctx_d.get("character") or "").strip()
        or str(od_d.get("name_zh") or od_d.get("name") or "").strip()
        or slug
        or out.name
    )
    resolved_slug = (
        str(slug or "").strip()
        or str(meta_d.get("slug") or "").strip()
        or str(ctx_d.get("slug") or "").strip()
        or str(od_d.get("slug") or "").strip()
        or out.name
    )
    # 产物归属核对 slug 绝不使用目录名 fallback（out.name 只是文件夹名，不是角色 slug），
    # 避免 --status --output-dir /path/to/my-folder 在目录名与角色 slug 不同时误报 fetch/annotate 未完成。
    verify_slug = (
        str(slug or "").strip()
        or str(meta_d.get("slug") or "").strip()
        or str(ctx_d.get("slug") or "").strip()
        or str(od_d.get("slug") or "").strip()
    )

    steps_done = {
        "fetch": _step_completed(str(out), "fetch", verify_slug),
        "annotate": _step_completed(str(out), "annotate", verify_slug),
        "analyze": _step_completed(str(out), "analyze", verify_slug),
        # validate 在 --resume 判据中刻意永不跳过；对外状态报告展示其产物是否已落盘
        "validate": (out / ARTIFACT.VALIDATION).is_file() or (out / ARTIFACT.PERSONA_VALIDATION).is_file(),
        "write": (
            (out / ARTIFACT.META).is_file()
            and (out / ARTIFACT.SKILL_MD).is_file()
            and _nonempty_md(out / "knowledge.md")
            and _nonempty_md(out / "persona.md")
        ),
    }
    completed_steps = [k for k, v in steps_done.items() if v]

    missing_deliverables = [fn for fn in ("knowledge.md", "persona.md") if not _nonempty_md(out / fn)]

    val_problems, validation_info = _collect_validation_problems(out)

    pipeline_data_ready = (out / ARTIFACT.CONTEXT).is_file() and steps_done["analyze"]
    has_validation_problem = bool(val_problems)

    is_skeleton_only = meta_d.get("delivery_status") == "skeleton_only"
    if not pipeline_data_ready:
        overall_status = "in_progress"
    elif missing_deliverables and is_skeleton_only:
        overall_status = "skeleton_only"
    elif missing_deliverables:
        overall_status = "awaiting_draft"
    elif has_validation_problem:
        overall_status = "needs_revision"
    else:
        overall_status = "ready"

    resume_cmd = f'python3 tools/pipeline.py --name "{resolved_name}" --output-dir "{out}" --resume'
    strict_resume_cmd = resume_cmd + " --strict"
    brief_path = out / "agent_brief.md"

    if overall_status == "in_progress":
        next_action: dict[str, Any] = {
            "action": "run_pipeline",
            "command": resume_cmd,
            "reason": "量化数据或上下文产物尚未齐备，先运行流水线数据阶段。",
        }
    elif overall_status in ("awaiting_draft", "skeleton_only"):
        reason = "读取 agent_brief.md（含硬契约、量化约束与原声证据）撰写缺失正文，完成后运行 after_write_command。"
        if overall_status == "skeleton_only":
            reason = "当前为 --allow-incomplete 骨架交付；" + reason
        next_action = {
            "action": "compose_draft",
            "brief_path": str(brief_path),
            "brief_exists": brief_path.is_file(),
            "files": missing_deliverables,
            "prompt_templates": [
                "tools/_prompts/knowledge_builder.md",
                "tools/_prompts/persona_builder.md",
            ],
            "after_write_command": strict_resume_cmd,
            "reason": reason,
        }
    elif overall_status == "needs_revision":
        next_action = {
            "action": "revise_and_revalidate",
            "brief_path": str(brief_path),
            "reports": [
                str(out / fn) for fn in (ARTIFACT.PERSONA_VALIDATION, ARTIFACT.VALIDATION) if (out / fn).is_file()
            ],
            "command": strict_resume_cmd,
            "reason": "正文已存在但校验未通过："
            + "；".join(val_problems[:3])
            + "。请结合简报第 2 节与校验报告定向修订。",
        }
    else:
        next_action = {
            "action": "done",
            "skill_dir": str(out),
            "skill_md": str(out / ARTIFACT.SKILL_MD),
            "reason": "正文齐备且基础校验通过，可直接挂载该目录作为角色 Skill 使用。",
        }

    return {
        "status": overall_status,
        "overall_status": overall_status,
        "slug": resolved_slug,
        "name": resolved_name,
        "output_dir": str(out),
        "delivery_status": meta_d.get("delivery_status"),
        "steps": steps_done,
        "completed_steps": completed_steps,
        "missing_deliverables": missing_deliverables,
        "brief_path": str(brief_path),
        "validation": validation_info,
        "next_action": next_action,
    }


def main():
    cli.require_assets()

    parser = argparse.ArgumentParser(
        description="明日方舟角色蒸馏流水线 —— 统一编排数据获取、量化分析、校验与 Skill 骨架/摘要生成",
    )
    parser.add_argument("--name", required=False, help="角色中文名（如 特蕾西娅；--status 时可省略）")
    parser.add_argument("--slug", help="角色 slug（自动从名称生成）")
    parser.add_argument(
        "--step",
        choices=["fetch", "annotate", "analyze", "validate", "write", "full"],
        default="full",
        help="执行步骤（默认 full）",
    )
    parser.add_argument("--output-dir", help="输出目录（默认 operators/<slug>）")
    parser.add_argument(
        "--status",
        action="store_true",
        help="只读查询当前角色目录的进度与下一步建议（输出 JSON，不联网、不写文件）",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="运行结束后在 stdout 最后一行输出单行 JSON 状态报告（含 status / overall_status / next_action）",
    )
    parser.add_argument(
        "--skip-fetch", action="store_true", help="跳过 PRTS 数据获取（使用目录中已有 operator_data.json）"
    )
    parser.add_argument(
        "--mode",
        choices=[MODE_SUBPROCESS, MODE_FUNCTION],
        default=MODE_SUBPROCESS,
        help="执行模式：subprocess（独立进程，默认）或 function（同进程，便于调试）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="断点续传：检测已有中间产物，跳过已完成的步骤（validate 永不跳过，保证正文修改后重新校验）",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅打印计划，不执行")
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="标注后逐条人工复核时期：覆盖 low/unknown 置信度行与 phase_scope=corpus 的"
        "语料级归属行（回车保留、输入时期 id 覆盖、q 结束）",
    )
    parser.add_argument(
        "--semantic",
        action="store_true",
        help="启用话语行为语义兜底（默认关闭：TF-IDF 原型匹配对中文短句精度有限，"
        "会产出「你会感染的」→宽慰 这类错标；开启后标签不进画像统计）",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "严格模式：把降级情况、校验未达标（如 Persona <60 / 设定冲突）以及缺少 AI 正文"
            "视为失败（退出码 1），用于 CI 与成品验收"
        ),
    )
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="显式允许 full 流水线在 knowledge.md / persona.md 尚未生成时仅以骨架交付（状态 skeleton_only，退出码 0）",
    )
    parser.add_argument(
        "--discover",
        help="自动发现剧情页面的前缀（如 DM、BB、SV），自动搜索所有匹配页面",
    )
    parser.add_argument(
        "--chapter",
        action="append",
        dest="chapters",
        help="手动指定剧情章节名（可多次使用，如 --chapter 'DM-1 埋藏' --chapter 'DM-2 遗愿'）",
    )

    args = parser.parse_args()

    # --status 只读分支：不构造会落盘的 runner，支持只传 --slug 或 --output-dir
    if args.status:
        slug_for_status = (args.slug or "").strip()
        derived_slug = slug_for_status
        if not derived_slug and args.name:
            from game_data_parser import to_slug

            derived_slug = to_slug(args.name.strip())
        if args.output_dir:
            status_dir = args.output_dir
        elif derived_slug:
            status_dir = str(assets.default_base_dir() / derived_slug)
        else:
            cli.fail_usage("--status 需要 --name、--slug 或 --output-dir 中的至少一个")
            return
        # 仅显式传 --slug 时才覆盖 slug；否则优先读取目录里 meta.json/context.json 已落盘的 slug，
        # 避免自定义过 slug 的角色在只读查询时按中文名拼音重算 slug 而误报「slug 不一致」警告。
        report = collect_pipeline_status(status_dir, slug=slug_for_status, name=args.name or "")
        if not report.get("slug") and derived_slug:
            report["slug"] = derived_slug
        cli.safe_print(json.dumps(report, ensure_ascii=False, indent=2))
        if report.get("status") == "not_found":
            sys.exit(1)
        return

    if not (args.name or "").strip():
        cli.fail_usage("执行流水线必须提供 --name <角色中文名>（若仅查询进度请使用 --status）")
        return

    # --skip-fetch 的离线短路收敛在 PipelineRunner._offline_scope 内，不永久污染进程环境
    if args.skip_fetch:
        logger.info("--skip-fetch：运行期间启用离线模式（ARKNIGHTS_OFFLINE=1）")

    try:
        cfg = PipelineConfig(
            name=args.name,
            slug=args.slug or "",
            output_dir=args.output_dir or "",
            mode=args.mode,
            skip_fetch=args.skip_fetch,
            chapters=args.chapters or [],
            discover=args.discover,
            resume=args.resume,
            dry_run=args.dry_run,
            strict=args.strict,
            semantic=args.semantic,
            interactive=args.interactive,
            allow_incomplete=args.allow_incomplete,
        )
    except ValueError as e:
        cli.fail_usage(f"配置验证失败: {e}")
        return

    runner = PipelineRunner(cfg)

    success = runner.run_full() if args.step == "full" else runner.run_step(args.step)

    exit_code = 0 if success else 1
    # 人机交接态语义：非严格模式下「等 AI 写正文」是正常流转，不当作程序故障返回非 0；
    # --strict（CI/成品验收）下缺正文依然非 0。
    if not success and args.step == "full" and runner.status == "awaiting_draft" and not cfg.strict:
        exit_code = 0

    if args.as_json:
        report = collect_pipeline_status(cfg.output_dir, slug=cfg.slug, name=cfg.name)
        report["overall_status"] = report.get("status")
        if args.step == "full":
            report["status"] = runner.status if runner.status != "init" else ("completed" if success else "failed")
        else:
            report["status"] = "completed" if success else "failed"
        report["exit_code"] = exit_code
        report["success"] = exit_code == 0
        cli.safe_print(json.dumps(report, ensure_ascii=False))

    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
