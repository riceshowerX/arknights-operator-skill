"""3.8.2 第二轮解除保留边界的回归测试（纯标准库，有/无 pypinyin、PyYAML、jsonschema 均可运行）。

覆盖本轮新放开的全部修改：
1. LAYER_WEIGHTS / overall_score 融合独立扩展维度 + 禁忌/风格/关系语气计分缺陷修正；
2. canon_checker.load_sources 默认拒绝缺失文件（不再静默丢来源）；
3. relationship_graph：错别名/错名库修正、泛化称谓防误抽、归一化环检测与大小写、
   自动机缓存键隔离、relationship_graph.json 自包含及下游优先消费、CLI 干净报错；
4. pipeline 缺 knowledge.md/persona.md 时不谎报完成（显式 --allow-incomplete 才可骨架通过）；
5. to_slug 跨有/无 pypinyin 环境确定性一致；
6. 内建话语行为规则 9 种全覆盖、文档 Prompt 别名与根 SKILL.md frontmatter 合规。
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
ROOT_DIR = TOOLS_DIR.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import canon_checker
import constants
import data_injector
import persona_validator
import pipeline
import relationship_graph as rg
import shared_utils
import speech_act_analyzer


class TestPersonaScoringRound2:
    def test_taboo_keywords_on_same_line_count_once(self):
        # 同一条台词同时命中同一禁忌的引号关键词与敏感词，只能记一次违规
        taboo = "禁止把干员当「棋子」牺牲"
        lines = ["我才不会把你们当棋子牺牲掉呢！"]  # _is_likely_dialogue: 以第一人称「我」开头且长度 < 50
        res = persona_validator.validate_layer5_taboos(lines, [taboo, "绝不说「笨蛋」"])
        assert res["testable_taboos"] == 2
        assert res["violated_taboos"] == 1
        assert res["violation_count"] == 1, "同一行同一禁忌不得按关键词数重复累加"
        assert res["score"] == 50.0, "禁忌评分应与 Layer 0/1/3/4 对齐为规则通过率"
        assert res["violations"][0]["keyword"] in res["violations"][0]["keywords"]

    def test_style_unobserved_catchphrase_is_neutral(self):
        style = {"catchphrases": "「难得」", "frequent_words": ["整合"], "self_reference": ""}
        # 完全没出现口头禅和高频词：中性 not_observed，score=None 不虚报 0 分也不虚报 100 分
        res = persona_validator.validate_layer2_style(["今天天气不错"], style)
        assert res["score"] is None and res["testable_checks"] == 0
        assert all(c["status"] == "not_observed" for c in res["checks"])
        # 出现了 1 次高频词（旧实现要求 >=3 次否则扣分为 rare）也应视为符合
        res2 = persona_validator.validate_layer2_style(["整合运动来了"], style)
        assert res2["score"] == 100.0

    def test_style_consistency_not_fake_100_when_skipped_or_info_only(self):
        skipped = persona_validator.validate_style_consistency(["你好"], {})
        assert skipped["skipped"] is True and skipped["score"] is None
        info_only = persona_validator.validate_style_consistency(
            ["你好"], {"dimensions": {"4_emotion_vocabulary": {"dominant": "平静"}}}
        )
        assert info_only["score"] is None and info_only["testable_checks"] == 0

    def test_validate_merges_style_consistency_into_overall(self, tmp_path):
        persona_md = "# 人设\n\n## Layer 0 核心人格\n- 从不说「笨蛋」\n\n## Layer 2 表达风格\n\n## Layer 5 边界与禁忌\n"
        dialogues = "今天我们去那边看看吧。\n我觉得这样可以。\n"  # 短句，中位长 ~10
        fp = {"global": {"dimensions": {"1_sentence_length": {"median": 200.0}}}}

        sub_a = tmp_path / "no_fp"
        sub_a.mkdir()
        (sub_a / "persona.md").write_text(persona_md, encoding="utf-8")
        (sub_a / "lines.txt").write_text(dialogues, encoding="utf-8")
        base_score = persona_validator.validate(str(sub_a / "persona.md"), str(sub_a / "lines.txt"))["overall_score"]

        sub_b = tmp_path / "with_fp"
        sub_b.mkdir()
        (sub_b / "persona.md").write_text(persona_md, encoding="utf-8")
        (sub_b / "lines.txt").write_text(dialogues, encoding="utf-8")
        (sub_b / "fingerprint.json").write_text(json.dumps(fp, ensure_ascii=False), encoding="utf-8")
        report = persona_validator.validate(str(sub_b / "persona.md"), str(sub_b / "lines.txt"))
        assert "style_consistency" in report["scored_layers"]
        assert report["extended_checks"]["style_consistency"]["score"] == 0.0
        assert report["overall_score"] < base_score, "低分风格指纹参与后应真实拉低 overall_score"

    def test_relationship_tone_skipped_when_no_graph(self):
        res = persona_validator.validate_relationship_tone(["你好"], {"layer4_relations": ["对博士温柔"]}, {})
        assert res["skipped"] is True and res["score"] is None


class TestLoadSourcesStrict:
    def test_missing_source_raises_by_default(self, tmp_path):
        f1 = tmp_path / "a.md"
        f1.write_text("萨卡兹", encoding="utf-8")
        with pytest.raises(FileNotFoundError):
            canon_checker.load_sources([str(f1), str(tmp_path / "missing.md")])
        # 目录也不能冒充来源文件
        with pytest.raises(FileNotFoundError):
            canon_checker.load_sources([str(tmp_path)])

    def test_cli_missing_source_exits_2_cleanly(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "canon_checker.py"), "--sources", str(tmp_path / "nope.md")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr


class TestRelationshipGraphRound2:
    def test_builtin_and_json_names_fixed(self):
        db, aliases = rg.load_operator_db()
        assert db["迷迭香"]["en"] == "Rosmontis"
        assert db["迷迭香"]["race"] == "菲林"
        assert db["早露"]["en"] == "Poca"
        assert db["W"]["en"] == "W"
        assert db["逻各斯"]["en"] == "Logos"
        assert rg.normalize_name("Rosa") == "早露"
        assert rg.normalize_name("Rosmontis") == "迷迭香"
        assert rg.normalize_name("Poca") == "早露"
        assert rg.normalize_name("Logos") == "逻各斯"
        assert rg.normalize_name("Wiš'adel") == "维什戴尔"

    def test_normalize_name_robustness_and_cycles(self):
        assert rg.normalize_name(None) is None  # type: ignore[arg-type]
        assert rg.normalize_name(123) is None  # type: ignore[arg-type]
        assert rg.normalize_name("   ") is None
        assert rg.normalize_name("amiya") == "阿米娅"
        assert rg.normalize_name("THERESA") == "特蕾西娅"
        cyclic = {"A": "B", "B": "A"}
        assert rg.normalize_name("A", {}, cyclic) is None
        chain = {"X": "Y", "Y": "阿米娅"}
        assert rg.normalize_name("x", rg._OPERATOR_DB_BUILTIN, chain) == "阿米娅"

    def test_generic_nicknames_not_extracted_from_prose(self):
        text = "她的兄长安慰了她，那个老女人摸了摸小兔子，人们传颂魔王的传说。"
        found = rg.extract_entities(text)
        assert found == [], f"泛化称谓不应从正文误抽角色实体，实得 {found}"
        assert rg.extract_entities("阿米娅看着博士。") == ["博士", "阿米娅"] or set(
            rg.extract_entities("阿米娅看着博士。")
        ) == {"阿米娅", "博士"}

    def test_ac_cache_isolated_by_alias_values(self):
        a1 = {"Theresa": "特蕾西娅"}
        a2 = {"Theresa": "阿米娅"}
        db = {"特蕾西娅": {}, "阿米娅": {}}
        e1 = rg.extract_entities("Theresa 来了", db, a1)
        e2 = rg.extract_entities("Theresa 来了", db, a2)
        assert e1 == ["特蕾西娅"]
        assert e2 == ["阿米娅"]

    def test_traditional_missing_input_clean_exit_2(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "relationship_graph.py"), "--input", str(tmp_path / "missing.md")],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr
        assert proc.stderr.strip(), "应有清晰的中文错误提示"

    def test_contextual_report_self_contained_and_injected(self, tmp_path):
        ctx_path = tmp_path / "context.json"
        lines = [
            {"id": "V000", "text": "阿米娅，我和博士一起去接你。", "speaker": "特蕾西娅", "source": "voice"},
            {"id": "V001", "text": "博士和特蕾西娅都在等我。", "speaker": "阿米娅", "source": "voice"},
            {"id": "V002", "text": "博士，特蕾西娅让我来找你。", "speaker": "阿米娅", "source": "voice"},
        ]
        ctx_path.write_text(
            json.dumps({"character": "W", "annotated_lines": lines}, ensure_ascii=False), encoding="utf-8"
        )
        out_report = tmp_path / "relationship_graph.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "relationship_graph.py"),
                "--context-json",
                str(ctx_path),
                "--output",
                str(out_report),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        report = json.loads(out_report.read_text(encoding="utf-8"))
        ctx_after = json.loads(ctx_path.read_text(encoding="utf-8"))
        assert isinstance(report.get("annotated_relations"), list)
        assert report["annotated_relations"] == ctx_after["annotated_relations"]

        # 下游 data_injector 的 relationships 段优先消费自包含 relationship_graph.json
        slug_dir = tmp_path / "w-slug"
        slug_dir.mkdir()
        (slug_dir / "context.json").write_text(
            json.dumps(
                {"character": "W", "annotated_relations": [{"to": "凯尔希", "type": "trust"}], "annotated_lines": []},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (slug_dir / "relationship_graph.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        text = data_injector.generate_data_context("w-slug", base_dir=str(tmp_path), sections=["relationships"])
        # context.json 里的凯尔希若不在自包含报告中则不应出现（仅验证文件选择逻辑）
        rel_report_targets = {r.get("to") or r.get("target") for r in report["annotated_relations"]}
        if "凯尔希" not in rel_report_targets:
            assert "来自 relationship_graph" in text


class TestPipelineCompletenessRound2:
    def _make_runner(self, tmp_path: Path, allow_incomplete: bool = False) -> pipeline.PipelineRunner:
        cfg = pipeline.PipelineConfig(
            name="W",
            slug="w",
            output_dir=str(tmp_path),
            mode=pipeline.MODE_FUNCTION,
            allow_incomplete=allow_incomplete,
        )
        return pipeline.PipelineRunner(cfg)

    def test_run_full_fails_when_persona_or_knowledge_missing(self, tmp_path, monkeypatch):
        for s in ("step_fetch", "step_annotate", "step_analyze"):
            monkeypatch.setattr(pipeline.PipelineRunner, s, lambda self: True)
        monkeypatch.setattr(pipeline.PipelineRunner, "step_validate", lambda self: True)
        # 模拟 skill_writer create 子工具成功（只写骨架文件）
        monkeypatch.setattr(pipeline.PipelineRunner, "_run_tool", lambda self, *a, **kw: True)
        (tmp_path / "meta.json").write_text("{}", encoding="utf-8")
        (tmp_path / "SKILL.md").write_text("# skeleton", encoding="utf-8")

        runner = self._make_runner(tmp_path)
        assert runner.run_full() is False
        assert runner.missing_deliverables == ["knowledge.md", "persona.md"]
        assert pipeline._step_completed(str(tmp_path), "write", "w") is False

        # 显式 opt-in allow_incomplete=True 才允许骨架状态通过
        runner_allow = self._make_runner(tmp_path, allow_incomplete=True)
        assert runner_allow.run_full() is True

        # 0 字节占位文件不算补齐；写入真实正文后才视为完成
        (tmp_path / "knowledge.md").write_text("", encoding="utf-8")
        (tmp_path / "persona.md").write_text("# persona body", encoding="utf-8")
        runner_empty_k = self._make_runner(tmp_path)
        assert runner_empty_k.run_full() is False

        (tmp_path / "knowledge.md").write_text("# knowledge body", encoding="utf-8")
        runner_done = self._make_runner(tmp_path)
        assert runner_done.run_full() is True
        assert pipeline._step_completed(str(tmp_path), "write", "w") is True


class TestSlugAndSpeechActRound2:
    def test_to_slug_cross_env_more_names(self):
        names = ["W（异格）", "阿米娅(近卫)", "逻各斯", "重岳", "缪尔赛思", "Wiš'adel", "Роса", "早露", "迷迭香"]
        results = []
        for code_flag in (True, False):
            prefix = "import sys; sys.modules['pypinyin'] = None; " if code_flag else ""
            code = (
                f"{prefix}import sys, json; sys.path.insert(0, {str(TOOLS_DIR)!r}); "
                f"import game_data_parser as g; sys.stdout.write(json.dumps([g.to_slug(n) for n in {names!r}]))"
            )
            proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
            assert proc.returncode == 0, proc.stderr
            results.append(json.loads(proc.stdout))
        assert results[0] == results[1]
        for s in results[0]:
            assert shared_utils.validate_slug(s) == s

    def test_builtin_speech_act_rules_cover_all_9_types(self):
        builtin_types = {r[1] for r in speech_act_analyzer._SPEECH_ACT_RULES_BUILTIN}
        assert builtin_types == set(constants.ACT_TYPE_LABELS)
        assert len(builtin_types) == 9
        loaded_fallback = speech_act_analyzer._load_speech_act_rules("/nonexistent/dir/rules.json")
        fallback_types = {r[1] for r in loaded_fallback}
        assert "directive" in fallback_types and "threat" in fallback_types


class TestDocsAndFrontmatterRound2:
    def test_root_skill_frontmatter_allowed_keys_only(self):
        text = (ROOT_DIR / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\n")
        fm = text.split("---\n", 2)[1]
        top_lines = [ln for ln in fm.splitlines() if ln and not ln.startswith((" ", "\t", "#"))]
        top_keys = {ln.split(":", 1)[0].strip() for ln in top_lines if ":" in ln}
        assert top_keys <= {"name", "description", "license", "allowed-tools", "metadata"}
        assert "version:" not in [ln.strip()[:8] for ln in top_lines]
        import re as _re

        pyproject_text = (ROOT_DIR / "pyproject.toml").read_text(encoding="utf-8")
        expected_ver = _re.search(r'^version\s*=\s*"([^"]+)"', pyproject_text, flags=_re.MULTILINE).group(1)
        assert f'version: "{expected_ver}"' in fm

    def test_prompt_uses_canonical_comfort_not_console(self):
        prompt = (TOOLS_DIR / "_prompts" / "persona_builder.md").read_text(encoding="utf-8")
        assert "console 占" not in prompt
