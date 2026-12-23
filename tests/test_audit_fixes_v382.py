"""针对 3.8.1 深度审查修复项的补充回归测试（纯标准库，不依赖 pypinyin / jsonschema / PyYAML）。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import data_injector  # noqa: E402
import persona_validator  # noqa: E402
import pipeline  # noqa: E402
import semantic_matcher  # noqa: E402
import skill_writer  # noqa: E402
import temporal_slicer  # noqa: E402
import version_manager  # noqa: E402


def run_cli(script: str, args: list[str], env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=60,
    )


class TestSemanticMatcherFixes(unittest.TestCase):
    def test_embed_unfitted_does_not_clobber(self) -> None:
        backend = semantic_matcher.TfidfBackend()
        with self.assertRaises(RuntimeError):
            backend.embed("测试")
        matcher = semantic_matcher.SemanticMatcher(backend=backend)
        matcher.fit(["悲伤的离别", "愤怒的呐喊", "温柔的安慰"])
        vec = backend.embed("悲伤")
        self.assertEqual(len(vec), len(backend._idf))

    def test_search_top_k_validation(self) -> None:
        m = semantic_matcher.SemanticMatcher()
        m.fit(["第一句", "第二句", "第三句"])
        with self.assertRaises(ValueError):
            m.search("第一", top_k=-1)
        self.assertEqual(m.search("第一", top_k=0), [])

    def test_cluster_respects_n_clusters(self) -> None:
        m = semantic_matcher.SemanticMatcher()
        # 4 段互不相交的语料：前 2 段开启新簇，达到 n_clusters=2 后其余并入已有簇，总数不突破上限
        m.fit(["沉默的清晨", "燃烧的战场", "陌生的消息", "遥远的星光"])
        clusters = m.cluster(n_clusters=2)
        self.assertEqual(len(clusters), 2)
        self.assertEqual(sum(len(c) for c in clusters), 4)
        with self.assertRaises(ValueError):
            m.cluster(n_clusters=0)

    def test_semantic_keyword_match_per_keyword_synonyms(self) -> None:
        m = semantic_matcher.SemanticMatcher()
        corpus = ["悲伤 哀伤 痛苦 煎熬 心碎", "怒火 暴怒 震怒 愤怒"] + [f"无关句子 {i}" for i in range(20)]
        m.fit(corpus)
        # “悲伤”和无关词“背叛”同时匹配一段悲伤文本；旧版共享 expanded_corpus 会让“背叛”也被连带抬分
        scores = semantic_matcher.semantic_keyword_match("心里满是哀伤", ["悲伤", "背叛"], matcher=m)
        self.assertLess(scores["背叛"], scores["悲伤"])


class TestPersonaValidatorFixes(unittest.TestCase):
    def _write_persona(self, d: Path) -> Path:
        p = d / "persona.md"
        p.write_text(
            "# P\n\n## Layer 0 核心规则\n- 不说谎\n\n## Layer 1 身份\n- 是医生\n\n"
            "## Layer 5 禁忌\n- 不骂人\n\n## 附录 备注\n- 这条是附录不是禁忌\n\n"
            "## Correction 记录\n- 修正A\n",
            encoding="utf-8",
        )
        return p

    def test_parse_persona_layer5_stops_at_any_h2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = self._write_persona(Path(td))
            parsed = persona_validator.parse_persona(str(p))
            self.assertIn("不骂人", parsed["layer5_taboos"])
            self.assertNotIn("这条是附录不是禁忌", parsed["layer5_taboos"])
            self.assertEqual(parsed["layer5_taboos"], ["不骂人"])
            self.assertEqual(parsed["corrections"], ["修正A"])

    def test_load_dialogues_csv_quoted_comma(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "lines.csv"
            f.write_text('label,text\n语音1,"我不会,放弃的"\n单栏行\n', encoding="utf-8")
            lines = persona_validator.load_dialogues(str(f), "csv")
            self.assertIn("我不会,放弃的", lines)
            self.assertIn("单栏行", lines)

    def test_empty_dialogues_cli_exit1_and_no_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p = self._write_persona(d)
            empty = d / "empty.txt"
            empty.write_text("   \n", encoding="utf-8")
            out = d / "out.json"
            r = run_cli("persona_validator.py", ["--persona", str(p), "--dialogues", str(empty), "--output", str(out)])
            self.assertEqual(r.returncode, 1)
            self.assertFalse(out.exists())
            self.assertIn("error", json.loads(r.stdout))

    def test_context_none_fields_do_not_crash_and_extended_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            p = self._write_persona(d)
            ctx = d / "context.json"
            ctx.write_text(
                json.dumps(
                    {
                        "annotated_lines": [
                            {"text": "我不会伤害别人", "source": "voice", "context": None},
                            {
                                "text": "请相信我",
                                "source": "voice",
                                "context": {"phase": None, "situation_type": ["x"]},
                            },
                            "not-a-dict",
                            {"text": "档案", "source": "archive", "context": {}},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            r = run_cli("persona_validator.py", ["--persona", str(p), "--context-json", str(ctx)])
            self.assertEqual(r.returncode, 0, r.stderr)
            report = json.loads(r.stdout)
            self.assertIn("behavior_consistency", report["extended_checks"])
            self.assertIn("overall_score", report)


class TestCanonCheckerFixes(unittest.TestCase):
    def test_missing_source_in_list_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            ok = d / "a.md"
            ok.write_text("身高 150cm，种族 萨卡兹。", encoding="utf-8")
            r = run_cli("canon_checker.py", ["--sources", str(ok), str(d / "missing.md")])
            self.assertEqual(r.returncode, 2)
            self.assertIn("不存在", r.stderr)

    def test_strict_mode_exits_1_but_writes_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            a = d / "a.md"
            b = d / "b.md"
            a.write_text("特蕾西娅是维多利亚的实际统治者。", encoding="utf-8")
            b.write_text("萨卡兹魔王是特蕾西娅。", encoding="utf-8")
            out = d / "report.json"
            r_normal = run_cli("canon_checker.py", ["--sources", str(a), str(b), "--output", str(out)])
            self.assertEqual(r_normal.returncode, 0, r_normal.stderr)
            r_strict = run_cli("canon_checker.py", ["--sources", str(a), str(b), "--output", str(out), "--strict"])
            self.assertEqual(r_strict.returncode, 1)
            self.assertTrue(out.is_file())
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["source_count"], 2)


class TestDataInjectorAndTemporalFixes(unittest.TestCase):
    def test_relationships_single_evolution_header_and_to_key(self) -> None:
        md = data_injector.format_relationships(
            {
                "annotated_relations": [
                    {"from": "W", "to": "特蕾西娅", "type": "trust", "confidence": "high", "trajectory": "逐渐信任"}
                ],
                "evolutions": [{"target": "特蕾西娅", "trajectory": [{"phase": "chernobog", "strength": 0.8}]}],
            }
        )
        self.assertEqual(md.count("**关系演变**："), 1)
        self.assertIn("**特蕾西娅**", md)

    def test_malformed_fields_do_not_crash(self) -> None:
        data_injector.format_speech_acts(
            {
                "behavioral_patterns": [{"confidence": "high", "rule": "x"}, None],
                "behavioral_chains": [{"sequence": ["a", 1, None]}],
                "type_distribution": {"comfort": "bad", "trust": 3},
            }
        )
        data_injector.format_temporal({"emotion_arc": {"arc": "x", "trajectory": ["a", 0.5, None]}})
        data_injector.format_fingerprint(
            {
                "sentence_length": {"percentiles": "bad"},
                "catchphrases": {"signature_phrases": ["bad", {"count": 2}, {"phrase": "嗨", "count": 3}]},
                "global": None,
            }
        )
        self.assertIn("非法", data_injector.generate_data_context("../evil", "/tmp"))

    def test_temporal_slicer_context_none_safe(self) -> None:
        ctx = {
            "annotated_lines": [
                {"text": "你好", "source": "voice", "context": None},
                {"text": "我在", "source": "voice", "context": {"phase": "chernobog"}},
                "junk",
            ],
            "timeline": None,
        }
        slices = temporal_slicer.build_slices(ctx)
        self.assertIn("chernobog", slices)
        m = temporal_slicer.compute_slice_metrics(ctx["annotated_lines"])
        self.assertEqual(m["line_count"], 2)


class TestEmptyContextRejectionAndFingerprint(unittest.TestCase):
    def test_speech_act_and_fingerprint_reject_empty_non_archive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctxp = Path(td) / "context.json"
            payload = {"character": "W", "annotated_lines": [{"text": "档案", "source": "archive", "context": None}]}
            ctxp.write_text(json.dumps(payload), encoding="utf-8")
            before = ctxp.read_text(encoding="utf-8")
            for script in ("speech_act_analyzer.py", "dialogue_fingerprint.py"):
                r = run_cli(script, ["--context-json", str(ctxp), "--output", str(Path(td) / f"{script}.json")])
                self.assertEqual(r.returncode, 1, f"{script}: {r.stderr}")
            self.assertEqual(ctxp.read_text(encoding="utf-8"), before)


class TestVersionAndSkillWriterFixes(unittest.TestCase):
    def test_list_versions_numeric_sort_and_filter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            for name in ("v1.10", "v1.2", "vbackup", "latest"):
                (base / "w" / "versions" / name).mkdir(parents=True)
            res = version_manager.list_versions("w", str(base))
            self.assertEqual([v["name"] for v in res["versions"]], ["v1.2", "v1.10"])

    def test_rollback_restores_context_and_syncs_meta_version(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            live = base / "w"
            vdir = live / "versions" / "v1"
            vdir.mkdir(parents=True)
            (vdir / "knowledge.md").write_text("旧知识", encoding="utf-8")
            (vdir / "meta.json").write_text(json.dumps({"version": "v1"}), encoding="utf-8")
            (vdir / "context.json").write_text(json.dumps({"from": "v1"}), encoding="utf-8")
            (live / "knowledge.md").write_text("新知识", encoding="utf-8")
            (live / "meta.json").write_text(json.dumps({"version": "v2.0"}), encoding="utf-8")
            res = version_manager.rollback_version("w", "v1", str(base), backup_before=False)
            self.assertTrue(res["success"], res)
            self.assertEqual(json.loads((live / "context.json").read_text(encoding="utf-8"))["from"], "v1")
            self.assertEqual(json.loads((live / "meta.json").read_text(encoding="utf-8"))["version"], "v1")
            bad = version_manager.rollback_version("w", "abc", str(base))
            self.assertFalse(bad["success"])
            self.assertTrue(bad.get("usage_error"))

    def test_render_skill_md_frontmatter_json_escaped_and_list_skills_profile_none(self) -> None:
        md = skill_writer._render_skill_md("w", 'A\\B\n"引号"')
        fm = md.split("---", 2)[1]
        values = {}
        for line in fm.strip().splitlines():
            k, v = line.split(":", 1)
            values[k.strip()] = json.loads(v.strip())  # YAML 双引号标量与 JSON 字符串兼容
        self.assertEqual(values["name"], "w")
        self.assertIn("引号", values["description"])
        self.assertNotIn("\n", values["description"])
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "s1"
            sd.mkdir()
            (sd / "meta.json").write_text(json.dumps({"profile": None}), encoding="utf-8")
            res = skill_writer.list_skills(td)
            self.assertTrue(res["success"])
            self.assertEqual(len(res["skills"]), 1)


class TestPipelineStrictOfflineAndResume(unittest.TestCase):
    def test_config_slug_strip_and_env_restore_on_skip_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "operator_data.json").write_text(json.dumps({"name_zh": "W"}), encoding="utf-8")
            cfg = pipeline.PipelineConfig(name="W", slug=" w ", output_dir=td, skip_fetch=True)
            self.assertEqual(cfg.slug, "w")
            runner = pipeline.PipelineRunner(cfg)
            orig_env = os.environ.get("ARKNIGHTS_OFFLINE")
            seen: list[str | None] = []

            def fake_run_tool(tool_name, args, desc="", **_kwargs):
                seen.append(os.environ.get("ARKNIGHTS_OFFLINE"))
                return True

            with mock.patch.object(runner, "_run_tool", side_effect=fake_run_tool):
                runner.run_step("annotate")
            self.assertTrue(seen)
            self.assertTrue(all(v == "1" for v in seen), seen)
            self.assertEqual(os.environ.get("ARKNIGHTS_OFFLINE"), orig_env)

    def test_step_validate_strict_rejects_low_quality_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            (out / "knowledge.md").write_text("知识", encoding="utf-8")
            (out / "persona.md").write_text("## Layer 0\n- 不说谎\n", encoding="utf-8")
            ctx = out / "context.json"
            ctx.write_text(json.dumps({"annotated_lines": [{"text": "你好"}]}), encoding="utf-8")
            cfg = pipeline.PipelineConfig(name="W", slug="w", output_dir=str(out), strict=True)
            runner = pipeline.PipelineRunner(cfg)

            def fake_run_tool(tool_name, args, desc=""):
                if tool_name == "canon_checker":
                    (out / "validation.json").write_text(json.dumps({"summary": {"conflicted": 1}}), encoding="utf-8")
                elif tool_name == "persona_validator":
                    (out / "persona_validation.json").write_text(
                        json.dumps({"overall_score": 42.0, "scored_layers": ["layer0"]}), encoding="utf-8"
                    )
                return True

            with mock.patch.object(runner, "_run_tool", side_effect=fake_run_tool):
                self.assertFalse(runner.step_validate())

    def test_step_completed_rejects_non_dict_or_broken_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            for content in ("broken", "{}"):
                (out / "fingerprint.json").write_text(content, encoding="utf-8")
                (out / "speech_act_profile.json").write_text('{"ok": 1}', encoding="utf-8")
                (out / "relationship_graph.json").write_text('{"ok": 1}', encoding="utf-8")
                (out / "temporal_rules.json").write_text('{"ok": 1}', encoding="utf-8")
                self.assertFalse(pipeline._step_completed(str(out), "analyze", "w"))


if __name__ == "__main__":
    unittest.main()
