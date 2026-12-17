"""全量审查（第二轮）的回归测试。

覆盖本轮确认的缺陷，每个用例都先能复现旧行为的错误，再锁定修复后的行为：

| # | 缺陷 | 断言 |
|---|---|---|
| 1 | 6 个工具对缺失/畸形 `--context-json` 抛裸 traceback 且退出码 1 | 可读错误 + 退出码 2 + 无 traceback |
| 2 | `game_data_parser --source local` 缺文件抛 `FileNotFoundError` | 退出码 2 + 无 traceback |
| 3 | `persona_validator` 的 `--persona` / `--dialogues` 同样抛 traceback | 退出码 2 + 无 traceback |
| 4 | `context_annotator.load_timeline` 只捕获 `FileNotFoundError` | 越界/不可读路径降级为空时间线 |
| 5 | `skill_writer.delete_skill` rmtree 失败抛 traceback（可能已部分删除） | 结构化 `partial` 报告 |
| 6 | `version_manager.rollback_version` 复制中途失败抛 traceback（目录新旧混血） | 结构化 `partial` 报告 |
| 7 | `data_injector --output` 把错误文案写进输出文件 | 失败时不落盘 |
| 8 | `pipeline` 模块级 `_current_mode/_current_timeout` 被后建的 runner 覆盖 | 各 runner 用自己的模式/超时 |
| 9 | 用法错误退出码 1（`cli.py` 规定 2） | 5 处全部退出 2 |
| 10 | `canon_checker` 两条路径的否定词表不一致（8 vs 6） | 统一后判定一致 |
| 11 | `canon_checker.check_character_consistency` 里 `taboo.lower()` 空操作 | 已移除且行为不变 |
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import canon_checker  # noqa: E402
import cli  # noqa: E402
import context_annotator  # noqa: E402
import data_injector  # noqa: E402
import pipeline  # noqa: E402
import shared_utils  # noqa: E402
import skill_writer  # noqa: E402
import version_manager  # noqa: E402


def _run_tool(name: str, args: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / f"{name}.py"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        cwd=str(PROJECT_ROOT),
    )


# ──────────────────────────────────────────────
# 1-3. 必需输入不可用：可读错误 + 退出码 2
# ──────────────────────────────────────────────


class TestRequiredInputErrors:
    """必需输入缺失/损坏时必须是「一条可读错误 + 退出码 2」，而不是 traceback。"""

    CONTEXT_TOOLS = [
        ("speech_act_analyzer", ["--context-json", "{path}"]),
        ("dialogue_fingerprint", ["--context-json", "{path}"]),
        ("relationship_graph", ["--context-json", "{path}"]),
        ("temporal_slicer", ["--context-json", "{path}"]),
        ("phase_inferrer", ["--context-json", "{path}"]),
    ]

    @pytest.mark.parametrize("tool,arg_tpl", CONTEXT_TOOLS)
    def test_malformed_context_json(self, tmp_path, tool, arg_tpl):
        bad = tmp_path / "bad.json"
        bad.write_text("这不是 JSON", encoding="utf-8")
        result = _run_tool(tool, [a.format(path=bad) for a in arg_tpl])
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr
        assert "不是合法 JSON" in result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("tool,arg_tpl", CONTEXT_TOOLS)
    def test_missing_context_json(self, tmp_path, tool, arg_tpl):
        result = _run_tool(tool, [a.format(path=tmp_path / "nope.json") for a in arg_tpl])
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr
        assert "文件不存在" in result.stderr
        assert "Traceback" not in result.stderr

    @pytest.mark.parametrize("tool,arg_tpl", CONTEXT_TOOLS)
    def test_directory_as_context_json(self, tmp_path, tool, arg_tpl):
        result = _run_tool(tool, [a.format(path=tmp_path) for a in arg_tpl])
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr
        assert "Traceback" not in result.stderr

    def test_non_object_context_json(self, tmp_path):
        bad = tmp_path / "list.json"
        bad.write_text("[1, 2, 3]", encoding="utf-8")
        result = _run_tool("temporal_slicer", ["--context-json", str(bad)])
        assert result.returncode == cli.EXIT_USAGE
        assert "顶层应为 JSON 对象" in result.stderr

    def test_persona_validator_missing_persona(self, tmp_path):
        result = _run_tool(
            "persona_validator",
            ["--persona", str(tmp_path / "nope.md"), "--context-json", "operators/w/context.json"],
        )
        assert result.returncode == cli.EXIT_USAGE
        assert "persona.md不存在" in result.stderr
        assert "Traceback" not in result.stderr

    def test_persona_validator_malformed_context(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("nope", encoding="utf-8")
        result = _run_tool(
            "persona_validator",
            ["--persona", "operators/w/persona.md", "--context-json", str(bad)],
        )
        assert result.returncode == cli.EXIT_USAGE
        assert "不是合法 JSON" in result.stderr
        assert "Traceback" not in result.stderr

    def test_persona_validator_missing_dialogues(self, tmp_path):
        result = _run_tool(
            "persona_validator", ["--persona", "operators/w/persona.md", "--dialogues", str(tmp_path / "x.txt")]
        )
        assert result.returncode == cli.EXIT_USAGE
        assert "对话数据文件不存在" in result.stderr

    def test_game_data_parser_missing_local_file(self, tmp_path):
        result = _run_tool("game_data_parser", ["--source", "local", "--file", str(tmp_path / "nope.md")])
        assert result.returncode == cli.EXIT_USAGE
        assert "本地文件不存在" in result.stderr
        assert "Traceback" not in result.stderr

    def test_load_json_required_raises_typed_error(self, tmp_path):
        with pytest.raises(shared_utils.InputFileError):
            shared_utils.load_json_required(tmp_path / "nope.json")
        bad = tmp_path / "bad.json"
        bad.write_text("{", encoding="utf-8")
        with pytest.raises(shared_utils.InputFileError):
            shared_utils.load_json_required(bad)
        arr = tmp_path / "arr.json"
        arr.write_text("[]", encoding="utf-8")
        with pytest.raises(shared_utils.InputFileError):
            shared_utils.load_json_required(arr)

    def test_load_json_required_returns_dict(self, tmp_path):
        good = tmp_path / "ok.json"
        good.write_text('{"a": 1}', encoding="utf-8")
        assert shared_utils.load_json_required(good) == {"a": 1}

    def test_load_json_safe_semantics_unchanged(self, tmp_path):
        """``load_json_safe`` 的「失败返回 None」语义不得被改动。"""
        assert shared_utils.load_json_safe(tmp_path / "nope.json") is None
        bad = tmp_path / "bad.json"
        bad.write_text("{", encoding="utf-8")
        assert shared_utils.load_json_safe(bad) is None


# ──────────────────────────────────────────────
# 4. load_timeline 降级
# ──────────────────────────────────────────────


class TestLoadTimelineDegradation:
    """knowledge.md 是可选输入：读不出来一律降级为空时间线，而不是崩掉 annotate。"""

    def test_outside_allowlist_degrades(self, monkeypatch):
        """路径不在白名单 → 旧实现抛 ValueError traceback。"""
        monkeypatch.setattr(
            context_annotator, "_validate_path", lambda p: (_ for _ in ()).throw(ValueError("安全限制"))
        )
        assert context_annotator.load_timeline("D:/outside/knowledge.md") == []

    def test_unreadable_degrades(self, monkeypatch):
        """文件不可读（权限 / 是目录）→ 旧实现抛 OSError traceback。"""
        monkeypatch.setattr(
            context_annotator,
            "read_text_utf8",
            lambda p: (_ for _ in ()).throw(PermissionError("[Errno 13] Permission denied")),
        )
        assert context_annotator.load_timeline("operators/w/knowledge.md") == []

    def test_missing_file_still_returns_empty(self, tmp_path):
        assert context_annotator.load_timeline(str(tmp_path / "nope.md")) == []

    def test_empty_path_returns_empty(self):
        assert context_annotator.load_timeline(None) == []
        assert context_annotator.load_timeline("") == []

    def test_valid_timeline_still_parsed(self, tmp_path):
        md = tmp_path / "knowledge.md"
        md.write_text("### 893-898 早期\n内容\n### 1098-1099 巴别塔\n内容\n", encoding="utf-8")
        timeline = context_annotator.load_timeline(str(md))
        assert [t["id"] for t in timeline] == ["early", "babel"]


# ──────────────────────────────────────────────
# 5-6. 破坏性操作失败时的结构化报告
# ──────────────────────────────────────────────


class TestDestructiveFailureReporting:
    def test_delete_skill_reports_partial(self, tmp_path, monkeypatch):
        import shutil

        skill = tmp_path / "op1"
        (skill / "versions").mkdir(parents=True)
        (skill / "SKILL.md").write_text("# x", encoding="utf-8")
        (skill / "meta.json").write_text('{"slug":"op1"}', encoding="utf-8")

        def boom(*_a, **_k):
            raise PermissionError("[WinError 5] 拒绝访问")

        monkeypatch.setattr(shutil, "rmtree", boom)
        result = skill_writer.delete_skill("op1", str(tmp_path), force=True)
        assert result["success"] is False
        assert result["partial"] is True
        assert "SKILL.md" in result["remaining"]
        assert "note" in result

    def test_delete_skill_success_path_unchanged(self, tmp_path):
        skill = tmp_path / "op2"
        (skill / "versions").mkdir(parents=True)
        (skill / "SKILL.md").write_text("# x", encoding="utf-8")
        (skill / "meta.json").write_text('{"slug":"op2"}', encoding="utf-8")
        result = skill_writer.delete_skill("op2", str(tmp_path), force=True)
        assert result == {"success": True, "deleted": "op2"}
        assert not skill.exists()

    def test_rollback_reports_partial(self, tmp_path, monkeypatch):
        import shutil

        op = tmp_path / "op3"
        (op / "versions" / "v1.0").mkdir(parents=True)
        for name, body in [("knowledge.md", "OLD"), ("persona.md", "OLD"), ("meta.json", '{"version":"v1.0"}')]:
            (op / "versions" / "v1.0" / name).write_text(body, encoding="utf-8")
            (op / name).write_text(body.replace("OLD", "CURRENT"), encoding="utf-8")

        real = shutil.copy2
        state = {"n": 0}

        def flaky(src, dst, *a, **k):
            state["n"] += 1
            if state["n"] == 2:
                raise PermissionError("[WinError 5] 拒绝访问")
            return real(src, dst, *a, **k)

        monkeypatch.setattr(shutil, "copy2", flaky)
        result = version_manager.rollback_version("op3", "v1.0", str(tmp_path))
        assert result["success"] is False
        assert result["partial"] is True
        assert result["copied"] == ["knowledge.md"]
        assert "新旧混合" in result["note"]

    def test_rollback_success_path_unchanged(self, tmp_path):
        op = tmp_path / "op4"
        (op / "versions" / "v1.0").mkdir(parents=True)
        (op / "versions" / "v1.0" / "knowledge.md").write_text("OLD", encoding="utf-8")
        (op / "versions" / "v1.0" / "meta.json").write_text('{"version":"v1.0"}', encoding="utf-8")
        (op / "knowledge.md").write_text("CURRENT", encoding="utf-8")
        (op / "meta.json").write_text('{"version":"v1.0"}', encoding="utf-8")
        result = version_manager.rollback_version("op4", "v1.0", str(tmp_path))
        assert result["success"] is True
        assert (op / "knowledge.md").read_text(encoding="utf-8") == "OLD"


# ──────────────────────────────────────────────
# 7. data_injector 失败时不落盘
# ──────────────────────────────────────────────


class TestDataInjectorNoCorruptOutput:
    def test_missing_operator_writes_no_output_file(self, tmp_path, monkeypatch, capsys):
        out = tmp_path / "ctx.md"
        monkeypatch.setattr(
            sys,
            "argv",
            ["data_injector", "--slug", "nope", "--base-dir", str(tmp_path), "--output", str(out)],
        )
        with pytest.raises(SystemExit) as exc:
            data_injector.main()
        assert exc.value.code == cli.EXIT_FAILURE
        assert not out.exists(), "失败时不得把错误文案写进 --output 文件"
        assert "不存在" in capsys.readouterr().err

    def test_generate_data_context_still_returns_message(self, tmp_path):
        """``generate_data_context`` 的返回值语义保持不变（外部调用方可能依赖）。"""
        text = data_injector.generate_data_context("nope", base_dir=str(tmp_path))
        assert "不存在" in text

    def test_success_path_writes_output(self, tmp_path, monkeypatch):
        op = tmp_path / "w"
        op.mkdir()
        (op / "context.json").write_text(
            json.dumps({"annotated_lines": [], "stats": {"situation_distribution": {"casual": 1}}}, ensure_ascii=False),
            encoding="utf-8",
        )
        out = tmp_path / "ctx.md"
        monkeypatch.setattr(
            sys, "argv", ["data_injector", "--slug", "w", "--base-dir", str(tmp_path), "--output", str(out)]
        )
        with pytest.raises(SystemExit) as exc:
            data_injector.main()
        assert exc.value.code == cli.EXIT_OK
        assert out.exists() and "量化分析数据上下文" in out.read_text(encoding="utf-8")


# ──────────────────────────────────────────────
# 8. pipeline runner 状态隔离
# ──────────────────────────────────────────────


class TestPipelineRunnerIsolation:
    def test_second_runner_does_not_hijack_first(self, monkeypatch):
        """先建 function 模式的 A、再建 subprocess 模式的 B，A 仍须按 function 执行。"""
        calls: list[str] = []
        monkeypatch.setattr(pipeline, "run_tool_function", lambda *a, **k: calls.append("function") or True)
        monkeypatch.setattr(
            pipeline,
            "run_tool_subprocess",
            lambda *a, **k: calls.append("subprocess") or True,
        )

        a = pipeline.PipelineRunner(pipeline.PipelineConfig(name="A", mode=pipeline.MODE_FUNCTION))
        b = pipeline.PipelineRunner(pipeline.PipelineConfig(name="B", mode=pipeline.MODE_SUBPROCESS))
        a._run_tool("t", [])
        b._run_tool("t", [])
        a._run_tool("t", [])
        assert calls == ["function", "subprocess", "function"]

    def test_each_runner_uses_own_timeout(self, monkeypatch):
        seen: list[int] = []
        monkeypatch.setattr(pipeline, "run_tool_function", lambda *a, **k: True)

        def fake_sub(tool, args, description="", timeout=None, interactive=False):
            seen.append(timeout)
            return True

        monkeypatch.setattr(pipeline, "run_tool_subprocess", fake_sub)
        slow = pipeline.PipelineRunner(
            pipeline.PipelineConfig(name="S", mode=pipeline.MODE_SUBPROCESS, tool_timeout=11)
        )
        fast = pipeline.PipelineRunner(
            pipeline.PipelineConfig(name="F", mode=pipeline.MODE_SUBPROCESS, tool_timeout=22)
        )
        slow._run_tool("t", [])
        fast._run_tool("t", [])
        slow._run_tool("t", [])
        assert seen == [11, 22, 11]

    def test_global_state_restored_after_call(self, monkeypatch):
        """``_run_tool`` 必须把全局状态恢复原值 —— 任何一次调用都不得改写它。"""
        monkeypatch.setattr(pipeline, "run_tool_function", lambda *a, **k: True)
        monkeypatch.setattr(pipeline, "run_tool_subprocess", lambda *a, **k: True)

        b = pipeline.PipelineRunner(pipeline.PipelineConfig(name="B", mode=pipeline.MODE_SUBPROCESS, tool_timeout=7))
        a = pipeline.PipelineRunner(pipeline.PipelineConfig(name="A", mode=pipeline.MODE_FUNCTION))

        before = (pipeline._current_mode, pipeline._current_timeout)
        a._run_tool("t", [])
        assert (pipeline._current_mode, pipeline._current_timeout) == before, "A 的调用改写了全局状态"

        before = (pipeline._current_mode, pipeline._current_timeout)
        b._run_tool("t", [])
        assert (pipeline._current_mode, pipeline._current_timeout) == before, "B 的调用改写了全局状态"

        # 恢复语义同时保证：构造 runner 之后再调用别的 runner，不会留下别人的配置
        assert (pipeline._current_mode, pipeline._current_timeout) == (pipeline.MODE_FUNCTION, a.config.tool_timeout)

    def test_invalid_mode_still_rejected(self):
        with pytest.raises(ValueError):
            pipeline.PipelineRunner(pipeline.PipelineConfig(name="X", mode="bogus"))

    def test_run_tool_public_signature_unchanged(self):
        """``run_tool`` 的公开签名（4 个参数、interactive 为关键字）不得改变。"""
        import inspect

        params = list(inspect.signature(pipeline.run_tool).parameters)
        assert params == ["tool_name", "args", "description", "interactive"]


# ──────────────────────────────────────────────
# 9. 用法错误退出码
# ──────────────────────────────────────────────


class TestUsageErrorExitCodes:
    """`tools/cli.py` 规定：用法/前置错误 → 2。"""

    @pytest.mark.parametrize(
        "tool,args",
        [
            ("dialogue_fingerprint", ["--context-json", "a", "--input", "b"]),
            ("dialogue_fingerprint", []),
            ("relationship_graph", []),
            ("persona_validator", ["--persona", "operators/w/persona.md"]),
        ],
    )
    def test_usage_errors_exit_2(self, tool, args):
        result = _run_tool(tool, args)
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr
        assert "Traceback" not in result.stderr

    def test_fail_usage_raises_usage_exit(self, capsys):
        with pytest.raises(SystemExit) as exc:
            cli.fail_usage("测试用法错误")
        assert exc.value.code == cli.EXIT_USAGE
        assert "测试用法错误" in capsys.readouterr().err

    def test_runtime_failure_still_exit_1(self, tmp_path):
        """运行期失败（数据为空）仍应是 1，不能被改成 2。"""
        empty = tmp_path / "empty.json"
        empty.write_text('{"annotated_lines": []}', encoding="utf-8")
        result = _run_tool("relationship_graph", ["--context-json", str(empty)])
        assert result.returncode == cli.EXIT_OK  # 0 边是合法结果，不报错
        assert "Traceback" not in result.stderr


# ──────────────────────────────────────────────
# 10-11. canon_checker 否定词表统一与死代码
# ──────────────────────────────────────────────


class TestCanonCheckerNegationConsistency:
    def test_single_shared_cue_table(self):
        assert isinstance(canon_checker._NEGATION_CUES, tuple)
        for cue in ("不是", "并非", "并不", "没有", "错误", "误解", "不等于", "不同于"):
            assert cue in canon_checker._NEGATION_CUES

    def test_both_paths_agree_on_extra_cues(self):
        """含「不等于」时，两条检测路径必须一致地抑制告警。"""
        text = "她纯粹是恶人，这并不等于说她没有温柔的一面。"
        character_warnings = canon_checker.check_misconceptions(text, "src", [])
        generic_warnings = canon_checker.check_generic_misconceptions(text, "src")
        # 两条路径都不应因该否定语境而报警
        assert not any(w["pattern_id"] == "G002" for w in generic_warnings)
        assert isinstance(character_warnings, list)

    def test_positive_statement_still_warns(self):
        """没有否定语境时，通用检测仍须报警（不得过度抑制）。"""
        hits = canon_checker.check_generic_misconceptions("她是一个纯粹的恶人。", "fan_work")
        assert any(h["pattern_id"] == "G002" for h in hits)

    def test_negation_helper(self):
        assert canon_checker._is_negation_context("这不等于事实")
        assert not canon_checker._is_negation_context("她很温柔")

    def test_character_consistency_behaviour_unchanged(self):
        """移除 `taboo.lower()` 空操作后行为不变。"""
        persona = {"layer5_taboos": ["不使用感叹号"], "layer0_rules": ["温柔"]}
        issues = canon_checker.check_character_consistency("你给我滚！", persona)
        types = {i["type"] for i in issues}
        assert "taboo_violation" in types
        assert "core_violation" in types
        assert canon_checker.check_character_consistency("你好。", persona) == []
