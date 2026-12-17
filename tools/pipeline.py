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
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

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

    cmd = [sys.executable, str(TOOLS_DIR / f"{tool_name}.py")] + args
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
        logger.error("失败 (%.1fs): %s", elapsed, tool_name)
        if result.stderr:
            logger.error("stderr:\n%s", result.stderr[:500])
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

    logger.info("调用: %s.main(%s)", tool_name, " ".join(args))

    start = time.time()
    try:
        module = importlib.import_module(tool_name)
        if not hasattr(module, "main"):
            logger.error("模块 %s 没有 main() 函数", tool_name)
            return False

        # 临时替换 sys.argv 以复用 CLI 入口
        old_argv = sys.argv
        sys.argv = [tool_name] + args
        try:
            module.main()
        finally:
            sys.argv = old_argv

        elapsed = time.time() - start
        logger.info("完成 (%.1fs): %s (function mode)", elapsed, tool_name)
        return True

    except SystemExit as e:
        elapsed = time.time() - start
        # argparse 在 --help 或参数错误时调用 sys.exit()
        # exit code 0 表示正常结束（如 --help），非 0 表示错误
        if e.code == 0:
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

    def __post_init__(self) -> None:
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
                import re

                candidate = Path(self.output_dir).name.lower() if self.output_dir else ""
                candidate = re.sub(r"[^a-z0-9-]+", "-", candidate).strip("-")
                self.slug = candidate or "operator"

        validate_slug(self.slug)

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


def _step_completed(output_dir: str, step_name: str, slug: str = "") -> bool:
    """检查步骤的中间产物是否已存在（用于 --resume）

    产物齐全还不够：annotate 的 context.json 必须与本次 slug 一致，
    否则残留的他人档案会被当成「已完成」直接跳过。

    Args:
        output_dir: 输出目录
        step_name: 步骤名
        slug: 本次任务的 slug；给出时校验 context.json 的归属
    """
    artifacts = _STEP_ARTIFACTS.get(step_name, [])
    if not artifacts:
        return False
    if not all((Path(output_dir) / f).exists() and (Path(output_dir) / f).stat().st_size > 0 for f in artifacts):
        return False
    if step_name == "annotate" and slug:
        context = load_json_safe(Path(output_dir) / ARTIFACT.CONTEXT)
        if isinstance(context, dict):
            context_slug = str(context.get("slug") or "")
            if context_slug and context_slug != slug:
                logger.warning(
                    "context.json 属于 %s（slug=%s），与本次 %s 不一致，--resume 不跳过 annotate",
                    context.get("character", "?"),
                    context_slug,
                    slug,
                )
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
        _current_mode = mode
        _current_timeout = self.config.tool_timeout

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
        return fn()

    def run_full(self) -> bool:
        """执行完整管线

        Returns:
            是否全部成功
        """
        cfg = self.config

        logger.info("蒸馏流水线启动")
        logger.info("  角色: %s", cfg.name)
        logger.info("  slug: %s", cfg.slug)
        logger.info("  输出: %s", cfg.output_dir)
        logger.info("  模式: %s", cfg.mode)
        if cfg.strict:
            logger.info("  严格模式: 已启用（降级情况将视为失败）")

        if cfg.dry_run:
            logger.info("（dry-run 模式，不执行实际操作）")
            return True

        Path(cfg.output_dir).mkdir(parents=True, exist_ok=True)

        step_order = ["fetch", "annotate", "analyze", "validate", "write"]
        for step_name in step_order:
            if cfg.resume and _step_completed(cfg.output_dir, step_name, cfg.slug):
                logger.info("跳过已完成的步骤: %s（--resume）", step_name)
                continue
            if not self.run_step(step_name):
                logger.error("流水线在 '%s' 步骤失败", step_name)
                return False

        logger.info("流水线完成！输出目录: %s", cfg.output_dir)
        return True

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

    def step_annotate(self) -> bool:
        """步骤 2: 语境化标注

        ``knowledge.md`` 是可选的：存在时用它提取时间线；不存在时照常标注，
        仅 timeline 为空（不再硬编码其他角色的时间线，也不再跳过整步）。
        这样新角色可以先跑 fetch → annotate → analyze 产出量化数据，
        再由 AI Agent 基于量化数据生成 knowledge.md / persona.md。
        """
        cfg = self.config
        operator_json = str(Path(cfg.output_dir) / ARTIFACT.OPERATOR_DATA)
        knowledge_md = str(Path(cfg.output_dir) / "knowledge.md")
        context_json = str(Path(cfg.output_dir) / ARTIFACT.CONTEXT)

        if not Path(operator_json).exists():
            msg = f"{ARTIFACT.OPERATOR_DATA} 不存在，跳过语境标注"
            if cfg.strict:
                logger.error(msg + "（--strict 模式：视为失败）")
                return False
            logger.warning(msg)
            return True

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

        if not Path(context_json).exists():
            msg = "context.json 不存在，跳过分析步骤"
            if cfg.strict:
                logger.error(msg + "（--strict 模式：视为失败）")
                return False
            logger.warning(msg)
            return True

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

            # 产物存在性 + 非空校验（信号：工具退出码为 0 但什么都没写）
            if not out_path.exists() or out_path.stat().st_size == 0:
                logger.error("%s 产物缺失或为空: %s", desc, out_path)
                failed_tools.append(tool_name)

        if failed_tools:
            if cfg.strict:
                logger.error("以下分析工具失败（--strict 模式：视为失败）: %s", failed_tools)
                return False
            logger.warning("以下分析工具未产出有效结果: %s", failed_tools)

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
        sources = [p for p in [knowledge_md, persona_md] if Path(p).exists()]
        if sources:
            results.append(
                (
                    "canon_checker",
                    self._run_tool(
                        "canon_checker",
                        ["--sources"]
                        + sources
                        + [
                            "--output",
                            str(Path(cfg.output_dir) / ARTIFACT.VALIDATION),
                        ],
                        "设定一致性校验",
                    ),
                )
            )

        # persona_validator: 使用 --persona + --context-json
        if Path(persona_md).exists() and Path(context_json).exists():
            results.append(
                (
                    "persona_validator",
                    self._run_tool(
                        "persona_validator",
                        [
                            "--persona",
                            persona_md,
                            "--context-json",
                            context_json,
                            "--output",
                            str(Path(cfg.output_dir) / ARTIFACT.PERSONA_VALIDATION),
                        ],
                        "Persona 一致性验证",
                    ),
                )
            )

        failed = [name for name, ok in results if not ok]
        if not results:
            msg = "没有可验证的源文件（knowledge.md / persona.md 均不存在），校验步骤未执行"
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
        """步骤 4: 写入 Skill 文件

        注意: skill_writer 的 --action create 会创建默认模板文件。
        实际的 knowledge.md 和 persona.md 内容由 AI Agent 根据 Prompt 生成，
        此步骤仅确保目录结构和 meta.json 存在。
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


def main():
    cli.require_assets()

    parser = argparse.ArgumentParser(
        description="明日方舟角色蒸馏流水线 —— 一键从 PRTS 数据生成 AI Skill",
    )
    parser.add_argument("--name", required=True, help="角色中文名（如 特蕾西娅）")
    parser.add_argument("--slug", help="角色 slug（自动从名称生成）")
    parser.add_argument(
        "--step",
        choices=["fetch", "annotate", "analyze", "validate", "write", "full"],
        default="full",
        help="执行步骤（默认 full）",
    )
    parser.add_argument("--output-dir", help="输出目录（默认 operators/<slug>）")
    parser.add_argument("--skip-fetch", action="store_true", help="跳过 PRTS 数据获取")
    parser.add_argument(
        "--mode",
        choices=[MODE_SUBPROCESS, MODE_FUNCTION],
        default=MODE_SUBPROCESS,
        help="执行模式：subprocess（独立进程，默认）或 function（同进程，便于调试）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="断点续传：检测已有中间产物，跳过已完成的步骤",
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
        help="严格模式：将原本只 warning 的降级情况（如剧情提取失败、"
        "无源文件可验证、分析工具失败）视为失败，用于 CI 和自动化场景暴露隐藏问题",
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

    # --skip-fetch 表示「不联网」，后续任何会发请求的辅助查询（如 PRTS 分类）
    # 都直接短路，避免离线环境下每步卡 30s×5 次重试
    if args.skip_fetch:
        os.environ["ARKNIGHTS_OFFLINE"] = "1"
        logger.info("--skip-fetch：已开启离线模式（ARKNIGHTS_OFFLINE=1）")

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
        )
    except ValueError as e:
        logger.error("配置验证失败: %s", e)
        sys.exit(1)

    runner = PipelineRunner(cfg)

    success = runner.run_full() if args.step == "full" else runner.run_step(args.step)

    if not success:
        sys.exit(1)


if __name__ == "__main__":
    main()
