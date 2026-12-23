#!/usr/bin/env python3
"""
v3.6.2 回归测试 — 修复代码审查中发现的问题

覆盖：
  1. skill_writer / pipeline 输出目录契约（末级名不必等于 slug）
  2. 新角色无 knowledge.md 时仍可完成标注；--strict 缺源文件时失败
  3. data_injector 默认输出包含关系段；兼容 speech_act_profile / fingerprint 真实 schema
  4. 无原始样本时不再伪造 p 值；小样本置信度按样本量折减
  5. persona_validator 无可测规则的层不再记 100 分
  6. 口头禅过滤 ASCII 标点（"....."）
  7. canon_checker layer0_rules 键名、markdown 加粗字段、阵营沿革相容性
  8. context_annotator 不再回填特蕾西娅时间线；--interactive 真正生效
  9. 其他小修复：usage_error 退出码、parse_local_file 字段补齐、兼容 slug

运行方式:
    python3 -m pytest tests/test_regression_v362.py -v
"""

import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).parent.parent / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import canon_checker  # noqa: E402
import cli  # noqa: E402
import context_annotator  # noqa: E402
import data_injector  # noqa: E402
import dialogue_fingerprint  # noqa: E402
import game_data_parser  # noqa: E402
import persona_validator  # noqa: E402
import pipeline  # noqa: E402
import skill_writer  # noqa: E402
import temporal_slicer  # noqa: E402

# ══════════════════════════════════════════════
# 1. 输出目录契约
# ══════════════════════════════════════════════


class TestOutputDirContract:
    def test_create_uses_explicit_output_dir(self, tmp_path):
        """output_dir 末级名与 slug 不同时，产物必须写进 output_dir"""
        out = tmp_path / "w-demo"
        result = skill_writer.create_default_skill("w", "W", output_dir=str(out))
        assert result["success"] is True
        assert Path(result["path"]) == out
        assert (out / "meta.json").exists()
        assert (out / "versions").is_dir()
        assert not (tmp_path / "w").exists(), "不应在父目录创建 slug 同名目录"

    def test_pipeline_step_write_passes_output_dir(self, tmp_path, monkeypatch):
        out = tmp_path / "not-the-slug"
        out.mkdir()
        calls: list[list[str]] = []

        def fake_run_tool(tool_name, args, description="", **_kwargs):
            calls.append([tool_name, *args])
            return True

        monkeypatch.setattr(pipeline, "run_tool", fake_run_tool)
        cfg = pipeline.PipelineConfig(
            name="W",
            slug="w",
            output_dir=str(out),
            mode=pipeline.MODE_FUNCTION,
        )
        assert pipeline.PipelineRunner(cfg).step_write() is True
        tool_name, *args = calls[0]
        assert tool_name == "skill_writer"
        assert "--output-dir" in args
        assert args[args.index("--output-dir") + 1] == str(out)
        assert "--base-dir" not in args

    def test_compat_config_empty_name_uses_output_dir_slug(self, tmp_path):
        cfg = pipeline.PipelineConfig(name="", output_dir=str(tmp_path / "amiya-run"))
        assert cfg.slug == "amiya-run"


# ══════════════════════════════════════════════
# 2. 新角色引导流程
# ══════════════════════════════════════════════


class TestPipelineBootstrap:
    @staticmethod
    def _prepare_work(tmp_path: Path, with_knowledge: bool = False) -> Path:
        work = tmp_path / "test-op"
        work.mkdir(parents=True, exist_ok=True)
        (work / "operator_data.json").write_text(
            json.dumps(
                {
                    "name_zh": "测试",
                    "slug": "test-op",
                    "source_url": "",
                    "voice_lines": [{"label": "交谈1", "text": "我在。"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        if with_knowledge:
            (work / "knowledge.md").write_text("# 测试\n", encoding="utf-8")
        return work

    @staticmethod
    def _capture(monkeypatch) -> list[list[str]]:
        calls: list[list[str]] = []

        def fake_run_tool(tool_name, args, description="", **_kwargs):
            calls.append([tool_name, *args])
            return True

        monkeypatch.setattr(pipeline, "run_tool", fake_run_tool)
        return calls

    def test_annotate_runs_without_knowledge_md(self, tmp_path, monkeypatch):
        work = self._prepare_work(tmp_path, with_knowledge=False)
        calls = self._capture(monkeypatch)
        cfg = pipeline.PipelineConfig(
            name="测试",
            slug="test-op",
            output_dir=str(work),
            mode=pipeline.MODE_FUNCTION,
        )
        assert pipeline.PipelineRunner(cfg).step_annotate() is True
        assert calls, "knowledge.md 缺失时仍应执行语境标注"
        assert "--knowledge-md" not in calls[0]

    def test_annotate_passes_knowledge_md_when_present(self, tmp_path, monkeypatch):
        work = self._prepare_work(tmp_path, with_knowledge=True)
        calls = self._capture(monkeypatch)
        cfg = pipeline.PipelineConfig(
            name="测试",
            slug="test-op",
            output_dir=str(work),
            mode=pipeline.MODE_FUNCTION,
        )
        assert pipeline.PipelineRunner(cfg).step_annotate() is True
        assert "--knowledge-md" in calls[0]

    def test_strict_validate_without_sources_fails(self, tmp_path):
        work = tmp_path / "empty-op"
        work.mkdir()
        cfg = pipeline.PipelineConfig(
            name="测试",
            slug="test-op",
            output_dir=str(work),
            mode=pipeline.MODE_FUNCTION,
            strict=True,
        )
        assert pipeline.PipelineRunner(cfg).step_validate() is False

    def test_non_strict_validate_without_sources_returns_true(self, tmp_path):
        work = tmp_path / "empty-op2"
        work.mkdir()
        cfg = pipeline.PipelineConfig(
            name="测试",
            slug="test-op",
            output_dir=str(work),
            mode=pipeline.MODE_FUNCTION,
            strict=False,
        )
        assert pipeline.PipelineRunner(cfg).step_validate() is True


# ══════════════════════════════════════════════
# 3. data_injector schema 与默认输出
# ══════════════════════════════════════════════


class TestDataInjectorV362:
    @staticmethod
    def _seed(tmp_path: Path) -> None:
        op = tmp_path / "w"
        op.mkdir()
        (op / "fingerprint.json").write_text(
            json.dumps(
                {
                    "operator": "W",
                    "global": {
                        "dimensions": {
                            "1_sentence_length": {
                                "type": "中句型",
                                "avg_length": 10,
                                "median": 10,
                                "stdev": 2,
                                "cv": 0.2,
                                "rhythm": "稳定",
                            },
                            "7_natural_imagery": {
                                "density": 0,
                                "interpretation": "极少使用自然意象",
                            },
                        },
                        "summary": "摘要",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (op / "speech_act_profile.json").write_text(
            json.dumps(
                {
                    "global": {"comfort": 0.5, "evade": 0.5},
                    "global_raw": {"comfort": 2, "evade": 2},
                    "total_acts": 4,
                    "lines_with_acts": 2,
                    "behavioral_patterns": [
                        {
                            "pattern": "high_evade",
                            "rule": "被追问时倾向回避",
                            "confidence": 0.8,
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (op / "context.json").write_text(
            json.dumps(
                {
                    "stats": {"situation_distribution": {"casual": 3}},
                    "annotated_relations": [
                        {
                            "from": "W",
                            "to": "凯尔希",
                            "type": "trust",
                            "confidence": "high",
                            "sources": ["L1"],
                            "trajectory": "早期→后期",
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def test_default_output_includes_relationships_and_context(self, tmp_path):
        self._seed(tmp_path)
        out = data_injector.generate_data_context("w", base_dir=str(tmp_path))
        assert "关系图谱" in out and "凯尔希" in out, "默认输出不应再跳过 relationships"
        assert "场景分布" in out, "context 段必须同时保留"
        assert "关系演变" in out and "早期→后期" in out

    def test_speech_act_new_schema_rendered(self, tmp_path):
        self._seed(tmp_path)
        out = data_injector.generate_data_context("w", base_dir=str(tmp_path))
        assert "被追问时倾向回避" in out, "应显示 rule 文本而不是内部代号"
        assert "行为类型分布" in out
        assert "宽慰/安抚" in out and "50.0%" in out

    def test_natural_imagery_reads_density(self, tmp_path):
        self._seed(tmp_path)
        out = data_injector.generate_data_context("w", base_dir=str(tmp_path))
        assert "极少使用自然意象" in out
        assert "密度未知" not in out


# ══════════════════════════════════════════════
# 4. 时序统计
# ══════════════════════════════════════════════


class TestTemporalSlicerV362:
    def test_no_raw_values_no_fabricated_pvalue(self):
        base = {
            "line_count": 30,
            "ellipsis_pct": 10.0,
            "avg_sentence_length": 8.0,
            "negation_pct": 10.0,
            "speech_act_distribution": {},
        }
        comp = {
            "line_count": 30,
            "ellipsis_pct": 50.0,
            "avg_sentence_length": 8.0,
            "negation_pct": 10.0,
            "speech_act_distribution": {},
        }
        diffs = temporal_slicer.compare_metrics_v2(base, comp)
        ell = next(d for d in diffs if d["metric"] == "ellipsis_pct")
        assert ell["p_value"] is None
        assert ell["effect_size"] is None
        assert ell["significance"] == "low"
        assert "test_note" in ell

    def test_small_sample_discounts_confidence(self):
        slices = {
            "a": [
                {"text": "我在。", "source": "voice", "context": {"phase": "a"}, "speech_acts": [{"type": "comfort"}]}
                for _ in range(30)
            ],
            "b": [
                {"text": "……", "source": "voice", "context": {"phase": "b"}, "speech_acts": [{"type": "evade"}]}
                for _ in range(6)
            ],
        }
        metrics = {k: temporal_slicer.compute_slice_metrics(v) for k, v in slices.items()}
        rules = temporal_slicer.generate_temporal_rules(
            slices,
            metrics,
            [{"id": "a"}, {"id": "b"}],
        )
        assert rules
        for r in rules:
            assert r["sample_size"] == 6
            assert r["low_sample"] is True
            assert r["confidence"] <= 0.95 * 6 / 20 + 1e-9

    def test_tiny_slice_generates_no_rules(self):
        slices = {
            "a": [
                {"text": "我在。", "source": "voice", "context": {"phase": "a"}, "speech_acts": [{"type": "comfort"}]}
                for _ in range(30)
            ],
            "b": [
                {"text": "……", "source": "voice", "context": {"phase": "b"}, "speech_acts": [{"type": "evade"}]}
                for _ in range(3)
            ],
        }
        metrics = {k: temporal_slicer.compute_slice_metrics(v) for k, v in slices.items()}
        assert (
            temporal_slicer.generate_temporal_rules(
                slices,
                metrics,
                [{"id": "a"}, {"id": "b"}],
            )
            == []
        )


# ══════════════════════════════════════════════
# 5. Persona 评分
# ══════════════════════════════════════════════


class TestPersonaScoreV362:
    def test_untestable_layers_excluded_and_weights_renormalized(self):
        core_keys = ("layer0", "layer1", "layer2", "layer3", "layer4", "layer5")
        layers = {name: {"score": 100, "testable_rules": 2} for name in core_keys}
        layers["layer0"] = {"score": 80, "testable_rules": 4}
        layers["layer1"] = {"score": None, "testable_rules": 0}
        layers["layer2"] = {"score": 50, "testable_checks": 2}
        layers["layer3"] = {"score": None, "testable_rules": 0}
        layers["layer4"] = {"score": None, "testable_rules": 0}
        layers["layer5"] = {"score": None, "testable_taboos": 0}
        # 显式 skipped=True 的扩展层即使带 score 也不参与加权
        layers["style_consistency"] = {"score": 100, "testable_checks": 0, "skipped": True}
        score = persona_validator._weighted_overall_score(layers)
        expected = (80 * 0.35 + 50 * 0.20) / (0.35 + 0.20)
        assert score == pytest.approx(expected)
        assert persona_validator._scored_layers(layers) == ["layer0", "layer2"]

    def test_extended_layers_included_when_scorable(self):
        layers = {
            "layer0": {"score": 100, "testable_rules": 2},
            "style_consistency": {"score": 0, "testable_checks": 1},
        }
        expected = (100 * persona_validator.LAYER_WEIGHTS["layer0"]) / (
            persona_validator.LAYER_WEIGHTS["layer0"] + persona_validator.LAYER_WEIGHTS["style_consistency"]
        )
        assert persona_validator._weighted_overall_score(layers) == pytest.approx(expected)
        assert persona_validator._scored_layers(layers) == ["layer0", "style_consistency"]

    def test_no_testable_rules_returns_none_score(self):
        res0 = persona_validator.validate_layer0(["我在。"], [])
        assert res0["score"] is None and res0["testable_rules"] == 0
        res5 = persona_validator.validate_layer5_taboos(["我在。"], [])
        assert res5["score"] is None and res5["testable_taboos"] == 0

    def test_legacy_layer_dicts_keep_old_weighting(self):
        layers = {name: {"score": 80} for name in persona_validator.LAYER_WEIGHTS}
        assert persona_validator._weighted_overall_score(layers) == pytest.approx(80.0)


# ══════════════════════════════════════════════
# 6. 口头禅标点过滤
# ══════════════════════════════════════════════


class TestFingerprintV362:
    def test_ascii_dots_are_filtered(self):
        dialogues = [{"text": "我在..... 我在....."} for _ in range(6)] + [
            {"text": "我会保护你。我会保护你。"} for _ in range(6)
        ]
        result = dialogue_fingerprint.analyze_catchphrases(dialogues, min_count=2)
        phrases = result.get("signature_phrases", [])
        values = [p.get("phrase", "") if isinstance(p, dict) else str(p) for p in phrases]
        assert "....." not in values
        assert all(v.strip(" .…。") != "" for v in values)


# ══════════════════════════════════════════════
# 7. canon_checker
# ══════════════════════════════════════════════


class TestCanonCheckerV362:
    def test_character_consistency_accepts_layer0_rules_key(self):
        issues = canon_checker.check_character_consistency(
            "你给我去死！",
            {"layer0_rules": ["说话温柔"]},
        )
        assert any(i["type"] == "core_violation" for i in issues)

    def test_faction_markdown_bold_extracted_as_one_value(self):
        claims = canon_checker.extract_canon_claims(
            "- **阵营**: 巴别塔（前）→ 整合运动（前）→ 罗德岛\n",
            "knowledge.md",
        )
        faction = [c for c in claims if c["field"] == "faction"]
        assert faction
        assert "巴别塔" in faction[0]["value"] and "罗德岛" in faction[0]["value"]

    def test_faction_history_is_compatible_not_conflicted(self):
        claims = [
            {
                "field": "faction",
                "field_label": "阵营",
                "value": "巴别塔（前）→ 整合运动（前）→ 罗德岛",
                "source": "knowledge.md",
            },
            {"field": "faction", "field_label": "阵营", "value": "罗德岛", "source": "persona.md"},
        ]
        result = canon_checker.cross_validate(claims)
        assert result[0]["status"] == "confirmed"
        assert "note" in result[0]


# ══════════════════════════════════════════════
# 8. context_annotator
# ══════════════════════════════════════════════


class TestContextAnnotatorV362:
    def test_load_timeline_none_or_missing_is_empty(self, tmp_path):
        assert context_annotator.load_timeline(None) == []
        assert context_annotator.load_timeline(str(tmp_path / "nope.md")) == []

    def test_build_context_has_no_theresa_timeline_leak(self):
        data = {
            "name_zh": "测试角色",
            "slug": "test-op",
            "source_url": "",
            "voice_lines": [{"label": "交谈1", "text": "博士，早上好。"}],
            "archives": [],
        }
        ctx = context_annotator.build_context_json(data, [], [])
        dumped = json.dumps(ctx, ensure_ascii=False)
        assert ctx["timeline"] == []
        assert "893-1072" not in dumped
        assert "被赦罪师复活" not in dumped

    def test_interactive_review_updates_low_confidence_line(self):
        lines = [
            {
                "id": "v_0",
                "source": "voice",
                "source_detail": "交谈1",
                "text": "...",
                "context": {"phase": "unknown"},
                "_inference_confidence": "low",
            }
        ]
        changed = context_annotator._review_low_confidence_lines(lines, input_fn=lambda _: "babel")
        assert changed == 1
        assert lines[0]["context"]["phase"] == "babel"
        assert lines[0]["_inference_confidence"] == "high"

    def test_interactive_review_enter_keeps_value(self):
        lines = [
            {
                "id": "v_0",
                "source": "voice",
                "source_detail": "交谈1",
                "text": "...",
                "context": {"phase": "unknown"},
                "_inference_confidence": "low",
            }
        ]
        assert context_annotator._review_low_confidence_lines(lines, input_fn=lambda _: "") == 0
        assert lines[0]["context"]["phase"] == "unknown"

    def test_interlocutor_inference_ignores_passing_mentions(self):
        """复查回归：只是提到名字（"你和X" / "你啊，X…"）不能当成对话对象"""
        fn = context_annotator.infer_interlocutor_from_content
        assert (
            fn("你啊，阿米娅身上的那个，怎么看凯尔希都有事情瞒着你吧？", known_characters=["博士", "阿米娅", "凯尔希"])
            is None
        )
        assert (
            fn(
                "真是愉快的其乐融融，这就是你和凯尔希在这里安心举办的宴会？",
                known_characters=["博士", "阿米娅", "凯尔希"],
            )
            is None
        )
        assert fn("博士，你来了。", known_characters=["博士", "阿米娅"]) == "博士"
        assert fn("我等你很久了，博士。", known_characters=["博士", "阿米娅"]) == "博士"

    def test_title_mapping_none_does_not_fall_back_to_content(self):
        """标题已映射为 None（如战斗结算）时，不应再用内容推断覆盖"""
        line = {"label": "4星结束", "text": "博士，辛苦了。"}
        result = context_annotator.annotate_voice_line(
            line, 0, default_phase="babel", all_voice_texts=["博士，辛苦了。"]
        )
        assert result["context"]["interlocutor"] is None


# ══════════════════════════════════════════════
# 9. 其他小修复
# ══════════════════════════════════════════════


class TestMiscV362:
    def test_usage_error_exit_code_is_2(self):
        assert cli.exit_code_for({"success": False, "usage_error": True}) == 2

    def test_parse_local_file_fills_required_fields(self, tmp_path):
        f = tmp_path / "amiya.md"
        f.write_text("---\nname_zh: 测试名\n---\n# 角色\n一些文本\n", encoding="utf-8")
        data = game_data_parser.parse_local_file(str(f))
        assert data["name_zh"] == "测试名"
        assert data["slug"]
        assert "source_url" in data

    def test_w_default_phase_is_current_rhodes(self):
        """3.8.0 起默认时期取「现时」：W 的履历从巴别塔一路到罗德岛，当前是 rhodes"""
        from constants import OPERATOR_DEFAULT_PHASE

        assert OPERATOR_DEFAULT_PHASE["W"] == "rhodes"
