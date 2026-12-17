"""全量审查修复的回归测试。

覆盖 7 个已确认缺陷，每个用例都先能复现旧行为的错误，再锁定修复后的行为：

| # | 缺陷 | 断言 |
|---|---|---|
| 1 | `prts_client.fetch_activity_info` 模板深度重复累加，模板永不闭合 | 不再读到后续模板的字段 |
| 2 | `story_extractor` 从不调用 `normalize_speaker_name` | 别名/括号注释的目标台词不再被丢弃 |
| 3 | `context_annotator.main()` 漏 pop `_inference_scope` | 内部字段不落盘 |
| 4 | `dialogue_fingerprint` 读资产却不自检 | 资产缺失时以退出码 2 失败 |
| 5 | `assets.REQUIRED_DATA_FILES` 缺 prototypes，与打包清单漂移 | 两份清单逐项相等 |
| 6 | `relationship_graph` 用置信度字符串排序 | 同强度下 high 排在 low 之前 |
| 7 | `constants.SLUG_RE` 与 `shared_utils._SLUG_FORMAT_RE` 互相矛盾 | 两者判定一致 |
| 8 | `version_manager` 用法错误退出码 1（契约要求 2） | 用法错误退出 2、运行期失败退出 1 |
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import assets  # noqa: E402
import cli  # noqa: E402
import context_annotator  # noqa: E402
import prts_client  # noqa: E402
import relationship_graph  # noqa: E402
import shared_utils  # noqa: E402
import story_extractor  # noqa: E402
from constants import SLUG_RE  # noqa: E402


def _load_packaging_script():
    """按路径加载打包校验脚本（它不是包内模块，不能直接 import）。"""
    script = PROJECT_ROOT / ".github" / "scripts" / "check_packaged_assets.py"
    spec = importlib.util.spec_from_file_location("check_packaged_assets", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run_tool(name: str, args: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    import os

    full_env = dict(os.environ)
    full_env["PYTHONUTF8"] = "1"
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / f"{name}.py"), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=full_env,
        cwd=str(PROJECT_ROOT),
    )


# ──────────────────────────────────────────────
# 1. fetch_activity_info 模板越界
# ──────────────────────────────────────────────


class TestFetchActivityInfoTemplateBounds:
    """模板闭合必须由大括号深度正确判定，不能读到模板之外。"""

    @staticmethod
    def _patch(monkeypatch, wikitext: str) -> None:
        monkeypatch.setattr(prts_client, "fetch_page_revisions", lambda _title: wikitext)

    def test_does_not_read_past_template_end(self, monkeypatch):
        """多行模板后面跟着另一个模板时，后者的字段不得混进来。

        旧实现把起始行的 ``{{`` 计数两次，depth 从 2 起步，闭合行只减到 1，
        于是永远不 break，一路把页面剩余部分都当成活动信息解析。
        """
        self._patch(
            monkeypatch,
            "{{活动信息\n|名称=生于黑夜\n|类型=支线故事\n}}\n"
            "== 后续章节 ==\n{{其他模板\n|名称=不应被采集的脏数据\n}}\n",
        )
        info = prts_client.fetch_activity_info("p")
        assert info == {"名称": "生于黑夜", "类型": "支线故事"}
        assert "不应被采集的脏数据" not in json.dumps(info, ensure_ascii=False)

    def test_single_line_template_is_parsed(self, monkeypatch):
        """单行模板 ``{{活动信息|名称=X}}`` 的字段必须被采集。"""
        self._patch(monkeypatch, "{{活动信息|名称=巴别塔|类型=主线}}")
        assert prts_client.fetch_activity_info("p") == {"名称": "巴别塔", "类型": "主线"}

    def test_nested_template_pipes_do_not_split_fields(self, monkeypatch):
        """嵌套模板内部的 ``|`` 不是字段分隔符。"""
        self._patch(monkeypatch, "{{活动信息\n|名称=伦蒂尼姆\n|提示={{color|red|警告}}\n}}\n")
        info = prts_client.fetch_activity_info("p")
        assert info["名称"] == "伦蒂尼姆"
        assert info["提示"] == "{{color|red|警告}}"

    def test_only_first_template_is_read(self, monkeypatch):
        """页面上出现两个活动信息模板时只取第一个。"""
        self._patch(monkeypatch, "{{活动信息\n|名称=第一个\n}}\n{{活动信息\n|名称=第二个\n}}\n")
        assert prts_client.fetch_activity_info("p") == {"名称": "第一个"}

    def test_reopening_marker_inside_template_does_not_reset_depth(self, monkeypatch):
        """模板内再次出现「活动信息」字样不得重置深度。"""
        self._patch(monkeypatch, "{{活动信息\n|说明=这是活动信息模板\n|名称=特蕾西娅\n}}\n|名称=脏数据\n")
        info = prts_client.fetch_activity_info("p")
        assert info["名称"] == "特蕾西娅"

    def test_no_template_returns_empty(self, monkeypatch):
        self._patch(monkeypatch, "{{其他模板\n|名称=X\n}}\n")
        assert prts_client.fetch_activity_info("p") == {}

    def test_empty_wikitext_returns_empty(self, monkeypatch):
        self._patch(monkeypatch, "")
        assert prts_client.fetch_activity_info("p") == {}


# ──────────────────────────────────────────────
# 2. 说话人名归一化接线
# ──────────────────────────────────────────────


class TestSpeakerNormalizationWired:
    """归一化必须真正作用于提取链路，否则目标台词会被静默丢弃。"""

    def test_script_format_keeps_parenthetical_target_lines(self):
        wikitext = '[name="特蕾西娅(幼年)"]我在。\n[name="特蕾西娅（魔王）"]你来了。\n[name="阿米娅"]博士。\n'
        results = story_extractor.extract_dialogues(wikitext, "特蕾西娅")
        assert sum(1 for d in results if d["is_target"]) == 2
        assert all(d["speaker"] == "特蕾西娅" for d in results if d["is_target"])

    def test_script_format_resolves_alias_to_target(self):
        results = story_extractor.extract_dialogues('[name="魔王"]你来了。\n', "特蕾西娅")
        assert len(results) == 1
        assert results[0]["is_target"] is True

    def test_wikitext_format_normalizes_too(self):
        wikitext = "'''特蕾西娅(幼年)'''：我在。\n'''阿米娅'''：博士。\n"
        results = story_extractor.extract_dialogues(wikitext, "特蕾西娅")
        assert sum(1 for d in results if d["is_target"]) == 1

    def test_non_target_speakers_are_untouched(self):
        results = story_extractor.extract_dialogues('[name="阿米娅(幼年)"]博士。\n', "特蕾西娅")
        assert len(results) == 1
        assert results[0]["speaker"] == "阿米娅"
        assert results[0]["is_target"] is False

    def test_target_line_count_matches_normalized_speakers(self):
        """端到端：带注释/别名的台词全部计入 ``total_target_lines``。"""
        wikitext = '[name="特蕾西娅(幼年)"]一。\n[name="魔王"]二。\n[name="特蕾西娅"]三。\n'
        results = story_extractor.extract_dialogues(wikitext, "特蕾西娅")
        assert sum(1 for d in results if d["is_target"]) == 3


# ──────────────────────────────────────────────
# 3. 内部字段泄漏
# ──────────────────────────────────────────────


class TestInternalFieldsNotLeaked:
    """``_inference_*`` 三个内部字段都不应写进 context.json。"""

    def test_main_strips_all_three_internal_fields(self, tmp_path, monkeypatch):
        operator_data = {
            "name_zh": "测试角色",
            "slug": "test-op",
            "voice_lines": [{"label": "交谈1", "text": "你好。"}],
            "archives": [{"text": "档案内容"}],
        }
        operator_json = tmp_path / "operator_data.json"
        operator_json.write_text(json.dumps(operator_data, ensure_ascii=False), encoding="utf-8")
        output = tmp_path / "context.json"

        monkeypatch.setattr(
            sys,
            "argv",
            ["context_annotator", "--operator-json", str(operator_json), "--output", str(output)],
        )
        context_annotator.main()

        context = json.loads(output.read_text(encoding="utf-8"))
        leaked = {k for line in context["annotated_lines"] for k in line if k.startswith("_")}
        assert not leaked, f"内部字段泄漏到 context.json: {leaked}"

    def test_annotation_still_records_scope_internally(self):
        """清理只发生在落盘前：行内仍带 scope 供 --interactive 复核使用。"""
        line = context_annotator.annotate_voice_line({"label": "交谈1", "text": "你好。"}, 0, "rhodes")
        assert line["_inference_scope"] in ("line", "corpus", "prior")

    def test_shipped_operator_archives_have_no_internal_fields(self):
        """随包的两个角色档案不得残留内部字段。"""
        for slug in ("w", "te-lei-xi-ya"):
            path = PROJECT_ROOT / "operators" / slug / "context.json"
            if not path.exists():
                pytest.skip(f"{path} 不存在")
            context = json.loads(path.read_text(encoding="utf-8"))
            leaked = {k for line in context.get("annotated_lines", []) for k in line if k.startswith("_")}
            assert not leaked, f"operators/{slug}/context.json 残留内部字段: {leaked}"


# ──────────────────────────────────────────────
# 4 & 5. 资产自检与清单漂移
# ──────────────────────────────────────────────


class TestAssetSelfCheck:
    def test_runtime_manifest_matches_packaging_manifest(self):
        """运行时自检清单与打包清单必须逐项一致。

        3.8.0 新增 prototypes 时只改了打包清单，运行时自检漏检，
        wheel 少打这个文件时 ``--semantic`` 会静默降级。
        """
        mod = _load_packaging_script()
        assert set(assets.REQUIRED_DATA_FILES) == set(mod.REQUIRED_DATA), (
            "资产清单漂移："
            f"运行时缺 {sorted(set(mod.REQUIRED_DATA) - set(assets.REQUIRED_DATA_FILES))}，"
            f"运行时多 {sorted(set(assets.REQUIRED_DATA_FILES) - set(mod.REQUIRED_DATA))}"
        )

    def test_prototypes_are_required_at_runtime(self):
        assert "speech_act_prototypes.json" in assets.REQUIRED_DATA_FILES

    def test_repo_assets_satisfy_self_check(self):
        assert assets.missing_data_files() == []
        assert assets.assert_data_assets().is_dir()

    def test_dialogue_fingerprint_fails_fast_when_assets_missing(self, tmp_path):
        """资产缺失必须以退出码 2 失败，而不是静默退回内建词典。"""
        context = PROJECT_ROOT / "operators" / "w" / "context.json"
        if not context.exists():
            pytest.skip("缺少样例 context.json")
        result = _run_tool(
            "dialogue_fingerprint",
            ["--context-json", str(context)],
            env={"ARKNIGHTS_DATA_DIR": str(tmp_path / "definitely-missing")},
        )
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr
        assert "领域资产缺失" in result.stderr

    def test_dialogue_fingerprint_succeeds_with_assets(self, tmp_path):
        context = PROJECT_ROOT / "operators" / "w" / "context.json"
        if not context.exists():
            pytest.skip("缺少样例 context.json")
        out = tmp_path / "fp.json"
        result = _run_tool("dialogue_fingerprint", ["--context-json", str(context), "--output", str(out)])
        assert result.returncode == 0, result.stdout + result.stderr
        assert out.exists() and out.stat().st_size > 0


# ──────────────────────────────────────────────
# 6. 置信度排序
# ──────────────────────────────────────────────


class TestConfidenceOrdering:
    @staticmethod
    def _edge(strength: float, confidence: str) -> dict:
        return {"from": "A", "to": "B", "type": "dialogue", "strength": strength, "confidence": confidence}

    def test_rank_table_orders_high_above_low(self):
        """排序权重必须是 high > medium > low，而不能落到字符串字典序。"""
        rank = relationship_graph._CONFIDENCE_RANK
        assert rank["high"] > rank["medium"] > rank["low"] > rank.get("unknown", 0)
        # 字典序会把 low 排在 high 前面——这正是旧实现的错误
        assert sorted(["high", "medium", "low"])[-1] == "medium"

    def test_equal_strength_ties_break_by_confidence(self):
        """强度相同时，高置信度的边必须排在前面。"""
        edges = [
            self._edge(0.5, "low"),
            self._edge(0.5, "high"),
            self._edge(0.5, "medium"),
        ]
        rank = relationship_graph._CONFIDENCE_RANK
        ordered = sorted(edges, key=lambda r: (r["strength"], rank[r["confidence"]]), reverse=True)
        assert [e["confidence"] for e in ordered] == ["high", "medium", "low"]

    def test_top_relations_prefers_high_confidence(self):
        """端到端：4 条证据（high）与 1 条证据（low）同强度时，high 排第一。"""
        lines = [
            {
                "id": f"L{i}",
                "source": "voice",
                "text": "凯尔希",
                "context": {"phase": "rhodes", "interlocutor": "凯尔希"},
            }
            for i in range(4)
        ] + [
            {"id": "M0", "source": "voice", "text": "阿米娅", "context": {"phase": "rhodes", "interlocutor": "阿米娅"}}
        ]
        result = relationship_graph.generate_contextual_relationships({"character": "W", "annotated_lines": lines})
        top = result["summary"]["top_relations"]
        assert top, "应当产出关系边"
        assert top[0]["to"] == "凯尔希"

    def test_missing_confidence_does_not_crash(self):
        """缺 confidence 字段时排序仍可运行。"""
        edges = [{"strength": 0.5}, {"strength": 0.5, "confidence": "high"}]
        rank = relationship_graph._CONFIDENCE_RANK
        ordered = sorted(edges, key=lambda r: (r.get("strength") or 0, rank.get(r.get("confidence"), 0)), reverse=True)
        assert ordered[0]["confidence"] == "high"


# ──────────────────────────────────────────────
# 7. slug 双重定义
# ──────────────────────────────────────────────


class TestSlugSingleSource:
    """两处 slug 正则必须同源，否则 pipeline 认可的 slug 会被自己的 schema 判非法。"""

    def test_schema_regex_is_the_security_gate(self):
        assert shared_utils._SLUG_FORMAT_RE is SLUG_RE

    @pytest.mark.parametrize("slug", ["w", "te-lei-xi-ya", "a1-b2", "w-", "a--b"])
    def test_both_validators_agree(self, slug):
        try:
            shared_utils.validate_slug(slug)
            gate_ok = True
        except ValueError:
            gate_ok = False

        errors = shared_utils.validate_context(
            {
                "character": "X",
                "slug": slug,
                "annotated_lines": [],
                "stats": {"total_lines": 0, "source_distribution": {}, "phase_distribution": {}},
            }
        )
        schema_ok = not any("slug" in e for e in errors)
        assert gate_ok == schema_ok, f"{slug!r}: validate_slug={gate_ok} 但 schema={schema_ok}"

    @pytest.mark.parametrize("slug", ["../etc/passwd", "foo/../../bar", "..", "", "W", "a b"])
    def test_path_traversal_still_rejected(self, slug):
        with pytest.raises(ValueError):
            shared_utils.validate_slug(slug)


# ──────────────────────────────────────────────
# 8. version_manager 退出码契约
# ──────────────────────────────────────────────


class TestVersionManagerExitCodes:
    """用法错误 → 2；运行期失败 → 1；成功 → 0（见 tools/cli.py 退出码规范）。"""

    @pytest.mark.parametrize("action", ["backup", "rollback", "list"])
    def test_missing_slug_is_usage_error(self, action):
        result = _run_tool("version_manager", ["--action", action])
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr

    def test_missing_version_is_usage_error(self):
        result = _run_tool("version_manager", ["--action", "rollback", "--slug", "w"])
        assert result.returncode == cli.EXIT_USAGE, result.stdout + result.stderr

    def test_runtime_failure_is_exit_1(self, tmp_path):
        (tmp_path / "guarded-op" / "versions").mkdir(parents=True)
        result = _run_tool(
            "version_manager",
            ["--action", "rollback", "--slug", "guarded-op", "--version", "v9.9", "--base-dir", str(tmp_path)],
        )
        assert result.returncode == cli.EXIT_FAILURE, result.stdout + result.stderr

    def test_success_is_exit_0(self, tmp_path):
        (tmp_path / "guarded-op" / "versions").mkdir(parents=True)
        result = _run_tool("version_manager", ["--action", "list", "--slug", "guarded-op", "--base-dir", str(tmp_path)])
        assert result.returncode == cli.EXIT_OK, result.stdout + result.stderr

    def test_usage_error_payload_is_machine_readable(self):
        """用法错误也要输出结构化 JSON，便于 CI/脚本判读。"""
        result = _run_tool("version_manager", ["--action", "backup"])
        payload = json.loads(result.stdout)
        assert payload["usage_error"] is True
        assert payload["success"] is False
