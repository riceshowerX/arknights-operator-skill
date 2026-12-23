#!/usr/bin/env python3
"""v3.9.1 独立终审防回归测试（离线、纯标准库断言，兼容有/无 pypinyin 与 PyYAML 环境）。

覆盖本轮对 v3.9.0 从公开 API、CLI 契约到跨模块数据链路的独立深度审查发现的真实缺陷：
  - shared_utils：非 str slug、Windows 保留设备名、孤立 UTF-16 代理项原子落盘崩溃、非字符串正则防御；
  - skill_writer：带 BOM / CRLF / 残缺 frontmatter 的 SKILL.md 在 force=False 下误覆盖用户手写段落、
    标记重复/逆序保护、多行 YAML description 块替换残留孤儿行；
  - persona_validator：代码围栏无状态跟踪导致假规则混入/截断层解析（含 ``` 与 ~~~）、
    三级子标题别名串层（### 身份差异 / ### 边界感）、correction 标题混入纠错列表、
    「暂无」全文一刀切误删真实纠错、中文顿号无空格列表、--strict 被 NaN 分数绕过；
  - agent_brief：_clean_text 吞掉数值 0、max_per_group=1 行为桶超上限、None/非数字参数容错、
    NaN 置信度污染排序、防串味红线误伤角色真实共同历史（巴别塔）、自检命令缺 --slug；
  - pipeline：collect_pipeline_status 在未校验/报告过期/存在误区或一致性 error/NaN 时误报 ready、
    目录名回退 slug 误伤 --status 产物归属判定、非严格模式 meta.delivery_status 与状态机自相矛盾、
    step_validate 漏检 pv 报告未落盘与角色一致性 error；
  - speech_act_analyzer / relationship_graph：context 为 JSON null 写回 context.json 引发下游连环崩溃、
    非 dict 行在 isinstance 守卫前访问 .get、行为链 confidence 为字符串/None 时 max 比较崩溃；
  - dialogue_fingerprint：prts-json 回退第三人称百科污染第一人称口吻、csv 引号/表头误删、
    analyze_catchphrases / _collect_all_metrics 遇 text=null 崩溃、compute_shifts 维度为 null 崩溃；
  - canon_checker：check_patterns/exclude_patterns 单字符串被逐字拆成正则、exclude_patterns 传 dict 崩溃、
    excluded 跨匹配模式残留导致后续模式漏报、同一来源重复陈述自证 confirmed/high、重复代码收敛；
  - game_data_parser / context_annotator：clean_wikitext 把「攻击力 < 3000 且防御 > 100」当 HTML 标签误删、
    英文 ## Voice 小节漏识别与 Markdown 表头混作语音台词、档案 None 被写成字符串 "None" 污染语料；
  - story_extractor / temporal_slicer / semantic_matcher：跨场景旁白污染、新场景开场旁白保留、
    内链括号误提为旁白、非目标说话人被跨期代号串名（维什戴尔→W）、compare_metrics / compute_shifts 脏值崩溃。
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT_DIR / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import agent_brief  # noqa: E402
import canon_checker  # noqa: E402
import context_annotator  # noqa: E402
import dialogue_fingerprint  # noqa: E402
import game_data_parser  # noqa: E402
import persona_validator  # noqa: E402
import pipeline  # noqa: E402
import relationship_graph  # noqa: E402
import semantic_matcher  # noqa: E402
import shared_utils  # noqa: E402
import skill_writer  # noqa: E402
import speech_act_analyzer  # noqa: E402
import story_extractor  # noqa: E402
import temporal_slicer  # noqa: E402
from artifacts import ANALYZE_ARTIFACTS  # noqa: E402

# ──────────────────────────────────────────────
# 1. shared_utils
# ──────────────────────────────────────────────


class TestSharedUtilsHardening:
    @pytest.mark.parametrize("bad", [None, 123, ["a"], {"slug": "a"}])
    def test_validate_slug_non_string_raises_value_error(self, bad) -> None:
        with pytest.raises(ValueError):
            shared_utils.validate_slug(bad)

    @pytest.mark.parametrize("bad", ["con", "CON", "Prn", "aux", "NUL", "com1", "COM9", "lpt1", "LPT9"])
    def test_validate_slug_windows_reserved_names(self, bad: str) -> None:
        with pytest.raises(ValueError):
            shared_utils.validate_slug(bad)

    @pytest.mark.parametrize("good", ["w", "w1", "com10", "con-x", "te-lei-xi-ya"])
    def test_validate_slug_normal_short_slugs_allowed(self, good: str) -> None:
        assert shared_utils.validate_slug(good) == good

    def test_split_sentences_handles_none_and_non_string(self) -> None:
        assert shared_utils.split_sentences(None) == []  # type: ignore[arg-type]
        assert shared_utils.split_sentences(123) == ["123"]  # type: ignore[arg-type]

    def test_atomic_write_json_and_text_with_lone_surrogates(self, tmp_path: Path) -> None:
        jpath = tmp_path / "s.json"
        shared_utils.atomic_write_json(jpath, {"text": "hi\ud800there", "t": "x\udfff"})
        loaded = json.loads(jpath.read_text(encoding="utf-8"))
        assert loaded["text"] == "hi\ud800there"
        assert loaded["t"] == "x\udfff"

        tpath = tmp_path / "s.txt"
        shared_utils.atomic_write_text(tpath, "你好🎉\ud800结尾")
        raw_bytes = tpath.read_bytes()
        assert b"\\ud800" in raw_bytes  # 以字面转义形式安全落盘，合法 UTF-8 可解码
        raw_bytes.decode("utf-8")
        # 确认无临时文件残留
        assert sorted(p.name for p in tmp_path.iterdir()) == ["s.json", "s.txt"]

    def test_regex_safety_non_string_and_empty(self) -> None:
        assert shared_utils.analyze_regex_safety(None) != []  # type: ignore[arg-type]
        assert shared_utils.analyze_regex_safety("   ") != []
        assert shared_utils.safe_compile_regex(None) is None  # type: ignore[arg-type]


# ──────────────────────────────────────────────
# 2. skill_writer.refresh_skill_md_from_artifacts
# ──────────────────────────────────────────────


def _write_artifacts_for_brief(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "meta.json").write_text(json.dumps({"name": "测试员", "slug": "tester"}), encoding="utf-8")


class TestSkillWriterPreservation:
    def test_bom_crlf_does_not_wipe_user_sections(self, tmp_path: Path) -> None:
        _write_artifacts_for_brief(tmp_path)
        begin, end = skill_writer.SKILL_BODY_BEGIN, skill_writer.SKILL_BODY_END
        old = (
            "\ufeff---\r\nname: tester\r\ndescription: old-desc\r\n---\r\n"
            "# 测试员\r\n\r\n用户手写前言，绝不能丢。\r\n"
            f"{begin}\r\n旧摘要\r\n{end}\r\n"
            "\r\n## 用户自定义附录\r\n手写的注意事项。\r\n"
        )
        (tmp_path / "SKILL.md").write_bytes(old.encode("utf-8"))
        res = skill_writer.refresh_skill_md_from_artifacts(tmp_path, "tester", "测试员")
        assert res["skill_md"] != "kept_user_custom" or res["changed"] is True
        new_text = (tmp_path / "SKILL.md").read_text(encoding="utf-8")
        assert "用户手写前言，绝不能丢。" in new_text
        assert "手写的注意事项。" in new_text
        assert "旧摘要" not in new_text

    def test_broken_frontmatter_still_preserves_user_prose(self, tmp_path: Path) -> None:
        _write_artifacts_for_brief(tmp_path)
        begin, end = skill_writer.SKILL_BODY_BEGIN, skill_writer.SKILL_BODY_END
        # 残缺 frontmatter（有 --- 开头但无闭合 ---），旧实现会 updated = new_full 把手写前言/后记全部清空
        old = f"---\nname: tester\n用户未写完的手写前言段落\n{begin}\n旧摘要\n{end}\n用户手写后记段落\n"
        (tmp_path / "SKILL.md").write_text(old, encoding="utf-8")
        skill_writer.refresh_skill_md_from_artifacts(tmp_path, "tester", "测试员")
        new_text = (tmp_path / "SKILL.md").read_text(encoding="utf-8")
        assert "用户未写完的手写前言段落" in new_text
        assert "用户手写后记段落" in new_text
        assert "旧摘要" not in new_text

    @pytest.mark.parametrize("mode", ["duplicate", "reversed", "only_begin"])
    def test_abnormal_markers_keep_user_custom_without_touching_file(self, tmp_path: Path, mode: str) -> None:
        _write_artifacts_for_brief(tmp_path)
        begin, end = skill_writer.SKILL_BODY_BEGIN, skill_writer.SKILL_BODY_END
        if mode == "duplicate":
            body = f"{begin}\n第一段手写\n{end}\n{begin}\n第二段手写\n{end}\n"
        elif mode == "reversed":
            body = f"{end}\n夹在中间的手写段落\n{begin}\n"
        else:
            body = f"{begin}\n只有开始标记的手写内容\n"
        old = "---\nname: tester\n---\n" + body
        (tmp_path / "SKILL.md").write_text(old, encoding="utf-8")
        res = skill_writer.refresh_skill_md_from_artifacts(tmp_path, "tester", "测试员")
        assert res["skill_md"] == "kept_user_custom"
        assert res["changed"] is False
        assert (tmp_path / "SKILL.md").read_text(encoding="utf-8") == old

    def test_multiline_yaml_description_replaced_cleanly(self, tmp_path: Path) -> None:
        _write_artifacts_for_brief(tmp_path)
        begin, end = skill_writer.SKILL_BODY_BEGIN, skill_writer.SKILL_BODY_END
        old = (
            "---\nname: tester\ndescription: >-\n  第一行描述\n  第二行描述\nlicense: MIT\n---\n"
            f"{begin}\n旧正文\n{end}\n"
        )
        (tmp_path / "SKILL.md").write_text(old, encoding="utf-8")
        skill_writer.refresh_skill_md_from_artifacts(tmp_path, "tester", "测试员")
        text = (tmp_path / "SKILL.md").read_text(encoding="utf-8")
        assert "第二行描述" not in text
        assert "第一行描述" not in text
        assert "description: >-" not in text
        assert "license: MIT" in text
        assert "\n---\n" in text

    def test_force_still_allows_full_reset(self, tmp_path: Path) -> None:
        _write_artifacts_for_brief(tmp_path)
        (tmp_path / "SKILL.md").write_text("完全自定义的手写文件", encoding="utf-8")
        res = skill_writer.refresh_skill_md_from_artifacts(tmp_path, "tester", "测试员", force=True)
        assert res["changed"] is True
        text = (tmp_path / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\n") or text.startswith("name:") or "测试员" in text


# ──────────────────────────────────────────────
# 3. persona_validator
# ──────────────────────────────────────────────


class TestParsePersonaRobustness:
    def _parse_text(self, tmp_path: Path, content: str) -> dict:
        p = tmp_path / "persona.md"
        p.write_text(content, encoding="utf-8")
        return persona_validator.parse_persona(str(p))

    def test_fenced_code_blocks_do_not_pollute_or_cut_off_layers(self, tmp_path: Path) -> None:
        md = (
            "## Layer 0：核心性格\n\n"
            "- 真实底线：绝不背弃同伴\n\n"
            "```python\n"
            "# 这是一行 Python 注释\n"
            "## 附录：代码里的示例标题\n"
            "## Layer 5 禁忌示例\n"
            "- 假规则：代码块里的字符串绝不生效\n"
            "```\n\n"
            "## Layer 1：身份\n\n"
            "- 真实身份：罗德岛干员\n"
        )
        parsed = self._parse_text(tmp_path, md)
        assert parsed["layer0_rules"] == ["真实底线：绝不背弃同伴"]
        assert "假规则：代码块里的字符串绝不生效" not in " ".join(parsed["layer0_rules"])
        assert "真实身份：罗德岛干员" in parsed["layer1_identity"]
        assert parsed["layer5_taboos"] == []  # 围栏内的「## Layer 5 禁忌示例」不应激活 Layer 5

    def test_tilde_fence_and_long_backtick_fence(self, tmp_path: Path) -> None:
        md = "## Layer 0：核心性格\n\n~~~~\n## 围栏内伪标题\n```\n~~~~\n## Layer 5：禁忌\n\n1、绝不背叛\n"
        parsed = self._parse_text(tmp_path, md)
        assert parsed["layer0_rules"] == []
        assert parsed["layer5_taboos"] == ["绝不背叛"]

    def test_h3_alias_subheadings_stay_in_current_layer(self, tmp_path: Path) -> None:
        md = (
            "## Layer 4：关系行为\n\n"
            "### 身份差异\n"
            "- 对同僚保持礼貌\n"
            "### 边界感\n"
            "- 不随意打听隐私\n"
            "### 描述 corrections 的示例\n"
            "- 对陌生人保持警惕\n"
        )
        parsed = self._parse_text(tmp_path, md)
        assert "对同僚保持礼貌" in parsed["layer4_relations"]
        assert "不随意打听隐私" in parsed["layer4_relations"]
        assert "对陌生人保持警惕" in parsed["layer4_relations"]
        assert parsed["layer1_identity"] == []
        assert parsed["layer5_taboos"] == []
        assert parsed["corrections"] == []

    def test_explicit_layer_h3_and_numbered_heading_still_work(self, tmp_path: Path) -> None:
        md = "### Layer 0：核心\n\n- 核心A\n\n## 一、Layer 1：身份\n\n- 身份B\n"
        parsed = self._parse_text(tmp_path, md)
        assert "核心A" in parsed["layer0_rules"]
        assert "身份B" in parsed["layer1_identity"]

    def test_corrections_item_level_placeholder_filtering(self, tmp_path: Path) -> None:
        md = (
            "## Correction 记录\n\n"
            "- 用户纠正：不要把「暂无」当成口头禅写进档案\n"
            "- （暂无记录）\n"
            "- 第二条真实纠错：遇到不确定的时期应留白\n"
        )
        parsed = self._parse_text(tmp_path, md)
        assert len(parsed["corrections"]) == 2
        assert "用户纠正：不要把「暂无」当成口头禅写进档案" in parsed["corrections"]
        assert "第二条真实纠错：遇到不确定的时期应留白" in parsed["corrections"]
        assert all("Correction" not in c for c in parsed["corrections"])

    def test_strict_mode_rejects_nan_overall_score(self, tmp_path: Path, monkeypatch) -> None:
        persona = tmp_path / "persona.md"
        persona.write_text("## Layer 0\n- 测试", encoding="utf-8")
        dialogues = tmp_path / "lines.txt"
        dialogues.write_text("你好。", encoding="utf-8")
        monkeypatch.setattr(
            persona_validator,
            "validate",
            lambda *a, **kw: {"overall_score": float("nan"), "scored_layers": 3},
        )
        monkeypatch.setattr(
            sys,
            "argv",
            ["persona_validator.py", "--persona", str(persona), "--dialogues", str(dialogues), "--strict"],
        )
        with pytest.raises(SystemExit) as exc_info:
            persona_validator.main()
        assert exc_info.value.code != 0


# ──────────────────────────────────────────────
# 4. agent_brief
# ──────────────────────────────────────────────


class TestAgentBriefEdgeCases:
    def test_clean_text_preserves_zero(self) -> None:
        assert agent_brief._clean_text(0) == "0"
        assert agent_brief._clean_text(None) == ""

    def _sample_lines(self, n: int = 20) -> list[dict]:
        lines = []
        for i in range(n):
            lines.append(
                {
                    "id": f"V{i:03d}",
                    "text": f"这是一句长度足够用于抽样的真实台词编号{i}。",
                    "source": "voice",
                    "speech_acts": [{"type": "invite", "confidence": 0.8}],
                    "context": {"interlocutor": f"对象{i % 3}", "situation_type": "casual"},
                }
            )
        return lines

    def test_max_per_group_one_respected_and_bad_inputs_safe(self) -> None:
        brief = agent_brief.select_voice_samples(self._sample_lines(), max_per_group=1)
        for bucket in ("by_interlocutor", "by_speech_act", "by_situation"):
            for _label, items in brief.get(bucket, []):
                assert len(items) <= 1, (bucket, _label, items)
        # None / 非数字 / None lines 不抛异常
        assert isinstance(agent_brief.select_voice_samples(None, max_per_group="bad"), dict)  # type: ignore[arg-type]

    def test_nan_confidence_does_not_poison_sorting(self) -> None:
        lines = self._sample_lines(8)
        lines[0]["speech_acts"] = [{"type": "invite", "confidence": float("nan")}]
        r1 = agent_brief.select_voice_samples(lines, max_per_group=4)
        r2 = agent_brief.select_voice_samples(lines, max_per_group=4)
        assert r1 == r2

    def test_contract_is_generic_and_self_check_has_slug(self, tmp_path: Path) -> None:
        _write_artifacts_for_brief(tmp_path)
        brief_md = agent_brief.format_brief_markdown(tmp_path, "tester", '测"试\n角色')
        assert "巴别塔经历" not in brief_md
        assert "特蕾西娅的慈悲口吻" not in brief_md
        assert "本角色自身真实参与过的历史事件" in brief_md
        assert '--slug "tester"' in brief_md
        assert "测\n角色" not in brief_md  # 角色名内换行被清理，不破坏 bash 命令行


# ──────────────────────────────────────────────
# 5. pipeline 状态机与 meta.delivery_status 一致性
# ──────────────────────────────────────────────


def _prepare_ready_state_dir(out: Path, pv_extra: dict | None = None, canon_extra: dict | None = None) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    (out / "context.json").write_text(
        json.dumps({"character": "测试员", "slug": "tester", "annotated_lines": [{"text": "你好"}]}),
        encoding="utf-8",
    )
    for artifact_name in ANALYZE_ARTIFACTS:
        (out / artifact_name).write_text(json.dumps({"ok": True}), encoding="utf-8")
    (out / "meta.json").write_text(json.dumps({"slug": "tester", "name": "测试员"}), encoding="utf-8")
    (out / "SKILL.md").write_text("---\nname: tester\ndescription: t\n---\n", encoding="utf-8")
    (out / "knowledge.md").write_text("测试员属于测试阵营，档案知识正文。", encoding="utf-8")
    (out / "persona.md").write_text("## Layer 0\n- 绝不放弃同伴。\n", encoding="utf-8")
    pv = {"overall_score": 88.0, "grade": "A"}
    if pv_extra:
        pv.update(pv_extra)
    canon = {"summary": {"conflicted": 0}, "misconception_warnings": []}
    if canon_extra:
        canon.update(canon_extra)
    (out / "persona_validation.json").write_text(json.dumps(pv), encoding="utf-8")
    (out / "validation.json").write_text(json.dumps(canon), encoding="utf-8")
    # 统一确保报告 mtime 晚于正文（同秒内靠 touch 拉开差距）
    future = time.time() + 5.0
    os.utime(out / "persona_validation.json", (future, future))
    os.utime(out / "validation.json", (future, future))
    return out


class TestPipelineStatusConsistency:
    def test_ready_when_clean_reports_exist(self, tmp_path: Path) -> None:
        out = _prepare_ready_state_dir(tmp_path / "ready")
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "ready"
        assert rep["next_action"]["action"] == "done"

    def test_never_validated_is_not_ready(self, tmp_path: Path) -> None:
        out = _prepare_ready_state_dir(tmp_path / "unvalidated")
        (out / "persona_validation.json").unlink()
        (out / "validation.json").unlink()
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "needs_revision"
        assert rep["next_action"]["action"] == "revise_and_revalidate"

    def test_missing_only_pv_report_is_not_ready(self, tmp_path: Path) -> None:
        out = _prepare_ready_state_dir(tmp_path / "no_pv")
        (out / "persona_validation.json").unlink()
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "needs_revision"

    @pytest.mark.parametrize(
        "canon_extra",
        [
            {"misconception_warnings": [{"id": "M001"}]},
            {"generic_pattern_warnings": [{"id": "G001"}]},
            {"character_consistency_issues": [{"severity": "error", "message": "x"}]},
        ],
    )
    def test_canon_strict_issues_prevent_ready(self, tmp_path: Path, canon_extra: dict) -> None:
        out = _prepare_ready_state_dir(tmp_path / "canon_bad", canon_extra=canon_extra)
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "needs_revision"
        assert rep["validation"]["problems"]

    def test_warning_level_consistency_issue_does_not_block_ready(self, tmp_path: Path) -> None:
        out = _prepare_ready_state_dir(
            tmp_path / "warn_ok",
            canon_extra={"character_consistency_issues": [{"severity": "warning"}]},
        )
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "ready"

    def test_nan_score_and_score_fallback(self, tmp_path: Path) -> None:
        out_nan = _prepare_ready_state_dir(tmp_path / "nan", pv_extra={"overall_score": float("nan")})
        (out_nan / "persona_validation.json").write_text('{"overall_score": NaN}', encoding="utf-8")
        assert pipeline.collect_pipeline_status(str(out_nan))["overall_status"] == "needs_revision"

        out_fallback = _prepare_ready_state_dir(tmp_path / "score_key")
        (out_fallback / "persona_validation.json").write_text('{"score": 90}', encoding="utf-8")
        assert pipeline.collect_pipeline_status(str(out_fallback))["overall_status"] == "ready"

    def test_stale_report_after_persona_edit_is_flagged(self, tmp_path: Path) -> None:
        out = _prepare_ready_state_dir(tmp_path / "stale")
        now = time.time()
        # 把报告时间拨到过去、正文修改时间拨到比报告晚 10 秒（超过 1 秒容差）
        os.utime(out / "persona_validation.json", (now - 20, now - 20))
        os.utime(out / "persona.md", (now - 5, now - 5))
        rep = pipeline.collect_pipeline_status(str(out))
        assert rep["overall_status"] == "needs_revision"
        assert any("过期" in p for p in rep["validation"]["problems"])

    def test_status_dir_name_does_not_corrupt_slug_matching(self, tmp_path: Path) -> None:
        # 自定义目录名，context.json 内 slug 是角色 slug，且 meta.json 缺 slug、od 缺 slug
        out = _prepare_ready_state_dir(tmp_path / "my-custom-folder")
        (out / "meta.json").write_text("{}", encoding="utf-8")
        (out / "operator_data.json").write_text(
            json.dumps({"name_zh": "测试员", "slug": "real-character-slug"}), encoding="utf-8"
        )
        (out / "context.json").write_text(
            json.dumps(
                {
                    "character": "测试员",
                    "slug": "real-character-slug",
                    "annotated_lines": [{"text": "你好"}],
                }
            ),
            encoding="utf-8",
        )
        rep = pipeline.collect_pipeline_status(str(out), slug="")
        # meta/context/od 均有真实 slug（real-character-slug），verify_slug 与 context.slug 一致
        assert rep["steps"]["annotate"] is True

    def test_run_full_non_strict_syncs_meta_delivery_status(self, tmp_path: Path, monkeypatch) -> None:
        out = tmp_path / "runner_out"
        cfg = pipeline.PipelineConfig(
            name="测试员",
            slug="tester",
            output_dir=str(out),
            skip_fetch=True,
            strict=False,
        )
        runner = pipeline.PipelineRunner(cfg)

        def _fake_run_step(step_name: str) -> bool:
            _prepare_ready_state_dir(out, pv_extra={"overall_score": 42.0})
            # persona_validation.json 刚写入，确保 mtime 不早于 persona.md
            now = time.time() + 10
            os.utime(out / "persona_validation.json", (now, now))
            os.utime(out / "validation.json", (now, now))
            return True

        monkeypatch.setattr(runner, "run_step", _fake_run_step)
        monkeypatch.setattr(runner, "_refresh_derived_outputs", lambda: None)
        assert runner.run_full() is True
        assert runner.status == "completed"  # 非严格布尔契约不变
        meta = json.loads((out / "meta.json").read_text(encoding="utf-8"))
        assert meta["delivery_status"] == "needs_revision"
        assert meta["validation_issues"]
        assert pipeline.collect_pipeline_status(str(out))["overall_status"] == "needs_revision"

    def test_step_validate_catches_missing_pv_file_and_char_error(self, tmp_path: Path, monkeypatch) -> None:
        out = tmp_path / "sv"
        out.mkdir(parents=True)
        (out / "persona.md").write_text("## Layer 0\n- 规则", encoding="utf-8")
        (out / "knowledge.md").write_text("正文", encoding="utf-8")
        (out / "context.json").write_text('{"annotated_lines": [{"text": "你好"}]}', encoding="utf-8")

        def _fake_tool(tool: str, args: list[str], label: str) -> bool:
            # 模拟工具声称退出码 0 但根本没写出 persona_validation.json
            if tool == "canon_checker":
                out_file = Path(args[args.index("--output") + 1])
                out_file.write_text(
                    json.dumps(
                        {
                            "summary": {"conflicted": 0},
                            "character_consistency_issues": [{"severity": "error", "message": "冲突"}],
                        }
                    ),
                    encoding="utf-8",
                )
            return True

        cfg = pipeline.PipelineConfig(
            name="测试员",
            slug="tester",
            output_dir=str(out),
            skip_fetch=True,
            strict=True,
        )
        runner = pipeline.PipelineRunner(cfg)
        monkeypatch.setattr(runner, "_run_tool", _fake_tool)
        assert runner.step_validate() is False


# ──────────────────────────────────────────────
# 6. speech_act_analyzer 与 relationship_graph 的 context: null 连环雷
# ──────────────────────────────────────────────


class TestSpeechActAndRelationshipRobustness:
    def test_classify_speech_acts_non_string(self) -> None:
        assert speech_act_analyzer.classify_speech_acts(None) == []  # type: ignore[arg-type]
        assert speech_act_analyzer.classify_speech_acts("") == []

    def test_classify_with_context_dirty_lines(self) -> None:
        res = speech_act_analyzer.classify_with_context(
            [None, "bad", {"text": None}, {"text": "请交给我吧"}], window="x"
        )  # type: ignore[arg-type]
        assert len(res) == 4
        assert res[0] == [] and res[1] == [] and res[2] == []
        assert speech_act_analyzer.classify_with_context(None) == []  # type: ignore[arg-type]

    def test_profile_and_chains_dirty_inputs(self) -> None:
        profile = speech_act_analyzer.build_speech_act_profile(
            [None, "bad", {"speech_acts": [None, {"type": "invite"}]}]
        )  # type: ignore[list-item]
        assert isinstance(profile, dict)
        chains = speech_act_analyzer.detect_behavior_chains(
            [
                {"speech_acts": [None, {"type": "invite", "confidence": "high"}]},
                {"speech_acts": [{"type": "comfort", "confidence": None}]},
                {"speech_acts": [{"type": "commit", "confidence": 0.9}]},
            ]
            * 2,
            min_chain_length=0,
        )
        assert isinstance(chains, list)
        assert speech_act_analyzer.detect_behavioral_patterns("not dict") == []  # type: ignore[arg-type]
        assert speech_act_analyzer.detect_behavioral_patterns({"by_situation": {"comfort": None}, "global": {}}) == []
        assert speech_act_analyzer.detect_emotion_asymmetry({"by_interlocutor": {"甲": None, "乙": [1]}}) == []

    def test_speech_act_cli_normalizes_null_context(self, tmp_path: Path, monkeypatch) -> None:
        ctx_path = tmp_path / "context.json"
        ctx_path.write_text(
            json.dumps(
                {
                    "annotated_lines": [
                        {"id": "V1", "text": "这件事交给我吧。", "source": "voice", "context": None},
                        {"id": "V2", "text": "别担心，有我在。", "source": "voice", "context": None},
                    ]
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(sys, "argv", ["speech_act_analyzer.py", "--context-json", str(ctx_path)])
        speech_act_analyzer.main()
        written = json.loads(ctx_path.read_text(encoding="utf-8"))
        for ln in written["annotated_lines"]:
            assert isinstance(ln["context"], dict)

    def test_relationship_graph_survives_null_context(self) -> None:
        dirty_lines = [
            {"text": "阿米娅，我们把矿石病治好。", "context": None},
            {"text": "凯尔希医生，我明白了。", "context": "not-dict"},
            "not-a-dict",
            {"text": None, "context": {}},
        ]
        inferred = relationship_graph._infer_line_relations(
            dirty_lines,
            "阿米娅",  # type: ignore[arg-type]
            relationship_graph._OPERATOR_DB_BUILTIN,
            relationship_graph._ALIAS_MAP_BUILTIN,
        )
        assert isinstance(inferred, list)
        ctx = {"character": "阿米娅", "annotated_lines": dirty_lines}
        out = relationship_graph.generate_contextual_relationships(ctx)
        assert isinstance(out, dict)

    def test_relationship_merge_and_evolution_dirty_inputs(self) -> None:
        g = relationship_graph.merge_relationships(
            [
                None,
                {"from": "A"},
                {"from": "A", "to": "B", "type": "盟友", "source": None, "context": {"x": 1}, "confidence": None},
            ],  # type: ignore[list-item]
            operator_db={"A": None},  # type: ignore[dict-item]
        )
        assert len(g["edges"]) == 1
        assert g["edges"][0]["confidence"] == "low"
        assert isinstance(relationship_graph.enrich_edges_with_strength(None, [None]), dict)  # type: ignore[arg-type]
        phases = {1: {"edges": [None, {"from": "A", "to": "B", "type": "盟友", "strength": "bad"}]}, "early": {}}
        assert isinstance(relationship_graph.detect_relationship_evolution(phases), list)  # type: ignore[arg-type]
        assert (
            relationship_graph.compute_relation_trajectories(
                phases,
                None,  # type: ignore[arg-type]
            )
            == []
        )


# ──────────────────────────────────────────────
# 7. dialogue_fingerprint
# ──────────────────────────────────────────────


class TestDialogueFingerprintRobustness:
    def test_prts_json_never_falls_back_to_third_person_archives(self, tmp_path: Path) -> None:
        p = tmp_path / "voices.json"
        p.write_text(
            json.dumps({"archives": [{"index": "档案1", "text": "特蕾西娅是萨卡兹的领袖。"}]}), encoding="utf-8"
        )
        assert dialogue_fingerprint.load_dialogues(str(p), "prts-json") == []

        p.write_text(json.dumps({"voice_lines": None}), encoding="utf-8")
        assert dialogue_fingerprint.load_dialogues(str(p), "prts-json") == []

        p.write_text(
            json.dumps({"voice_lines": [None, {"text": None}, {"text": ""}, "bad", {"title": "问候", "text": "你好"}]}),
            encoding="utf-8",
        )
        lines = dialogue_fingerprint.load_dialogues(str(p), "prts-json")
        assert len(lines) == 1 and lines[0]["text"] == "你好" and lines[0]["label"] == "问候"

    def test_csv_quoted_commas_and_header_detection(self, tmp_path: Path) -> None:
        p = tmp_path / "d.csv"
        p.write_text('label,text\nmy_label,正文含 label 字样\n问候,"你好, 世界"\n单行文本\n', encoding="utf-8")
        lines = dialogue_fingerprint.load_dialogues(str(p), "csv")
        texts = [x["text"] for x in lines]
        assert "正文含 label 字样" in texts
        assert "你好, 世界" in texts  # 不带引号
        assert "单行文本" in texts

    def test_dirty_dialogues_and_shifts_do_not_crash(self) -> None:
        dirty = [None, {"text": None}, "bad", {"text": 123}, {"text": "我们绝不放弃……！"}]  # type: ignore[list-item]
        assert isinstance(dialogue_fingerprint.generate_fingerprint(dirty), dict)
        assert isinstance(dialogue_fingerprint.analyze_catchphrases(dirty), dict)
        assert dialogue_fingerprint.compute_shifts({}, {}) == {}
        assert (
            dialogue_fingerprint.compute_shifts(
                {"dimensions": {"1_sentence_length": None, "2_pause_markers": {"ellipsis_pct": "bad"}}},
                {"s1": {"dimensions": {"4_emotion_vocabulary": None}}},
            )
            == {}
        )
        ok_shift = dialogue_fingerprint.compute_shifts(
            {"dimensions": {"1_sentence_length": {"avg_length": 10}}},
            {"s1": {"dimensions": {"1_sentence_length": {"avg_length": 4}}}},
        )
        assert "s1" in ok_shift


# ──────────────────────────────────────────────
# 8. canon_checker
# ──────────────────────────────────────────────


class TestCanonCheckerFixes:
    def test_builtin_misconceptions_unchanged_contract(self) -> None:
        assert len(canon_checker._load_builtin_misconceptions()) == 4
        assert [m["id"] for m in canon_checker.BUILTIN_MISCONCEPTIONS] == ["M001", "M002", "M003", "M004"]

    def test_custom_patterns_single_string_not_split_into_chars(self, tmp_path: Path) -> None:
        f = tmp_path / "m.json"
        f.write_text(
            json.dumps(
                [
                    {
                        "id": "C001",
                        "wrong": "错",
                        "correct": "对",
                        "check_patterns": "我不在",
                        "exclude_patterns": "只是假设",
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        loaded = canon_checker.load_misconceptions(str(f))
        custom = next(m for m in loaded if m["id"] == "C001")
        assert len(custom["check_patterns"]) == 1
        assert custom["check_patterns"][0]["pattern"] == "我不在"
        assert custom["exclude_patterns"] == ["只是假设"]

        # 排除词为整串匹配而非逐字：含「只是假设」时不报警，仅含「假」或「设」单字时正常报警
        warns_with_exc = canon_checker.check_misconceptions("我不在，只是假设这样说。", "s", [custom])
        assert warns_with_exc == []
        warns_real = canon_checker.check_misconceptions("如果假说是真的呢？我不在！", "s", [custom])
        assert len(warns_real) == 1

    def test_exclude_patterns_object_array_and_bad_pattern_items(self, tmp_path: Path) -> None:
        f = tmp_path / "m2.json"
        f.write_text(
            json.dumps(
                [
                    {
                        "id": "C002",
                        "check_patterns": [{"pattern": None}, {"pattern": 123}, {"pattern": "王权"}, None],
                        "exclude_patterns": [{"pattern": "并非"}, "不是", {"pattern": None}],
                    }
                ],
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        loaded = canon_checker.load_misconceptions(str(f))
        custom = next(m for m in loaded if m["id"] == "C002")
        assert len(custom["check_patterns"]) == 1
        assert custom["exclude_patterns"] == ["并非", "不是"]
        # 不应抛 TypeError: unhashable type: 'dict'
        assert canon_checker.check_misconceptions("王权并非她独有", "s", [custom]) == []

    def test_invalid_regex_in_custom_skipped_not_crash(self, tmp_path: Path) -> None:
        f = tmp_path / "bad_re.json"
        f.write_text(json.dumps([{"id": "B1", "check_patterns": ["["]}]), encoding="utf-8")
        loaded = canon_checker.load_misconceptions(str(f))
        assert all(m["id"] != "B1" for m in loaded)
        assert len(loaded) == 4

    def test_excluded_flag_does_not_leak_to_next_pattern(self) -> None:
        # 第 1 个模式命中但被排除词豁免；隔 250 字后的第 2 个模式不在排除词上下文内，必须正常报警
        filler = "无关背景填充文字。" * 25
        text = f"这是旧说法例外：血魔。\n{filler}\n这里真的说了血魔永生不死。"
        m = [
            {
                "id": "T_EX",
                "wrong": "w",
                "correct": "c",
                "check_patterns": [{"pattern": "血魔", "warning": "w1"}, {"pattern": "永生不死", "warning": "w2"}],
                "exclude_patterns": ["旧说法例外"],
            }
        ]
        warns = canon_checker.check_misconceptions(text, "src", m)
        assert len(warns) == 1
        assert warns[0]["warning"] == "w2"

    def test_cross_validate_dedupes_sources_and_skips_dirty_claims(self) -> None:
        same_source_twice = [
            {"field": "race", "value": "萨卡兹", "source": "prts"},
            {"field": "race", "value": "萨卡兹", "source": "prts"},
            None,
            {"field": None, "value": "x"},
            {"field": "height", "value": None, "source": "s"},
        ]
        res = canon_checker.cross_validate(same_source_twice)  # type: ignore[arg-type]
        assert len(res) == 1
        assert res[0]["source_count"] == 1
        assert res[0]["status"] == "unverified"  # 同一来源重复写两次不能自证 confirmed/high

        two_sources = canon_checker.cross_validate(
            [
                {"field": "race", "value": "萨卡兹", "source": "prts"},
                {"field": "race", "value": "萨卡兹", "source": "persona.md"},
            ]
        )
        assert two_sources[0]["status"] == "confirmed" and two_sources[0]["source_count"] == 2
        assert canon_checker.cross_validate("bad") == []  # type: ignore[arg-type]

    def test_rate_source_reliability_none(self) -> None:
        assert canon_checker.rate_source_reliability(None) == "unknown"  # type: ignore[arg-type]


# ──────────────────────────────────────────────
# 9. game_data_parser 与 context_annotator
# ──────────────────────────────────────────────


class TestParserAndAnnotatorFixes:
    def test_clean_wikitext_keeps_comparison_operators(self) -> None:
        s = '当攻击力 < 3000 且防御 > 100 时触发天赋。<span style="color:red">注意</span><br/>第二行'
        cleaned = game_data_parser.clean_wikitext(s)
        assert "攻击力 < 3000 且防御 > 100" in cleaned
        assert "<span" not in cleaned and "</span>" not in cleaned
        assert "注意" in cleaned and "第二行" in cleaned
        assert game_data_parser.clean_wikitext(None) == ""  # type: ignore[arg-type]
        assert isinstance(game_data_parser.extract_operator_data_from_wikitext(None, "测试"), dict)  # type: ignore[arg-type]

    def test_voice_table_header_filtered_and_english_section_recognized(self, tmp_path: Path) -> None:
        p = tmp_path / "op.md"
        p.write_text(
            "# 测试员\n\n## Voice\n\n"
            "| 标签 | 文本 |\n| --- | --- |\n| 问候 | 你好，博士。 |\n\n## 档案\n\n真实档案段落。\n",
            encoding="utf-8",
        )
        out = game_data_parser.parse_local_file(str(p))
        labels = [v["label"] for v in out["voice_lines"]]
        texts = [v["text"] for v in out["voice_lines"]]
        assert "你好，博士。" in texts
        assert "文本" not in labels and "标签" not in labels

    def test_annotate_voice_line_and_archive_never_produce_none_strings(self) -> None:
        res = context_annotator.annotate_voice_line({"label": None, "title": None, "text": None}, 0)  # type: ignore[arg-type]
        assert res["text"] == "" and isinstance(res["text"], str)
        assert isinstance(res["source_detail"], str)

        ctx = context_annotator.build_context_json(
            {"name_zh": "测试员", "voice_lines": [], "archives": [None, {"text": None}, "   ", "有效档案"]},
            [None, "bad"],  # type: ignore[list-item]
            [],
        )
        archive_texts = [ln["text"] for ln in ctx["annotated_lines"] if ln.get("source") == "archive"]
        assert archive_texts == ["有效档案"]

    def test_review_low_confidence_lines_handles_null_context_and_eof(self) -> None:
        lines = [{"source": "voice", "text": "嗯", "context": None, "_inference_confidence": "low"}]

        def _eof(_prompt: str) -> str:
            raise EOFError

        assert context_annotator._review_low_confidence_lines(lines, input_fn=_eof) == 0  # type: ignore[arg-type]
        assert context_annotator._review_low_confidence_lines(None, input_fn=_eof) == 0  # type: ignore[arg-type]


# ──────────────────────────────────────────────
# 10. story_extractor / temporal_slicer / semantic_matcher
# ──────────────────────────────────────────────


class TestStoryTemporalAndSemanticFixes:
    def test_script_narration_does_not_cross_scene_boundary(self) -> None:
        wiki = (
            '== 第一幕 ==\n[name="特蕾西娅"]第一幕的话。\n[name=""]第一幕结尾的环境旁白。\n'
            "== 第二幕 ==\n"
            '[name=""]第二幕开场的旁白。\n[name="特蕾西娅"]第二幕的第一句话。\n'
        )
        rows = story_extractor.extract_dialogues(wiki, "特蕾西娅")
        texts = [r["text"] for r in rows]
        assert len(rows) >= 2
        r1 = next(r for r in rows if r["text"] == "第一幕的话。")
        r2 = next(r for r in rows if r["text"] == "第二幕的第一句话。")
        assert not any("第一幕结尾" in n for n in r2["narration"])
        # 新场景标题之后的开场旁白应当保留给新场景第一句台词
        assert any("第二幕开场的旁白" in n for n in r2["narration"])
        assert r1["scene"] != r2["scene"]
        assert texts  # 非空

    def test_wikitext_inner_link_parentheses_not_narration(self) -> None:
        wiki = "== 场景 ==\n'''特蕾西娅'''：喝下[[恢复药剂(中)|药剂]]（微笑）。\n"
        rows = story_extractor.extract_dialogues(wiki, "特蕾西娅")
        assert len(rows) == 1
        assert "药剂" in rows[0]["text"] and "(中)" not in "".join(rows[0]["narration"])
        assert all(n != "中" for n in rows[0]["narration"])

    def test_speaker_alias_cross_period_only_for_target(self) -> None:
        assert story_extractor.normalize_speaker_name("维什戴尔", "阿米娅") == "维什戴尔"
        assert story_extractor.normalize_speaker_name("维什戴尔", "W") == "W"
        assert story_extractor.normalize_speaker_name("魔王", "阿米娅") == "魔王"
        assert story_extractor.normalize_speaker_name("魔王", "特蕾西娅") == "特蕾西娅"
        assert story_extractor.normalize_speaker_name("Doctor", "阿米娅") == "博士"

    def test_temporal_functions_dirty_inputs_safe(self) -> None:
        assert temporal_slicer.compute_slice_metrics(None) == {"line_count": 0}  # type: ignore[arg-type]
        assert temporal_slicer.compare_metrics(None, {}) == []  # type: ignore[arg-type]
        assert (
            temporal_slicer.compare_metrics(
                {"avg_sentence_length": "ten", "line_count": None},
                {"avg_sentence_length": 5, "line_count": "x"},
                with_significance=True,
                base_values="bad",  # type: ignore[arg-type]
            )
            == []
        )
        arc = temporal_slicer.detect_emotion_arc(
            {"p1": None, "p2": {"ellipsis_pct": "high"}, "p3": {"ellipsis_pct": 20}},  # type: ignore[dict-item]
            None,  # type: ignore[arg-type]
        )
        assert isinstance(arc, dict) and arc["arc"] != "insufficient_data"
        assert temporal_slicer.temporal_rule_eligibility(None) == {}  # type: ignore[arg-type]
        assert temporal_slicer.temporal_rule_eligibility({"p1": None})["p1"]["eligible"] is False  # type: ignore[dict-item]

    def test_semantic_matcher_handles_none_and_nan_scores(self) -> None:
        m = semantic_matcher.SemanticMatcher(backend=semantic_matcher.TfidfBackend())
        m.fit(["你好", "再见"])
        assert semantic_matcher._tokenize(None) == []  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            m.search("你好", top_k="bad")  # type: ignore[arg-type]

        class _NanBackend(semantic_matcher.TfidfBackend):
            def similarity(self, a: str, b: str) -> float:
                return float("nan")

        m2 = semantic_matcher.SemanticMatcher(backend=_NanBackend())
        m2.fit(["甲", "乙"])
        res = m2.search("甲", top_k=2)
        assert all(math.isfinite(score) for _, score in res)
