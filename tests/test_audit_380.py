"""3.8.0 审查修复的回归测试

覆盖第二轮深审发现并修复的问题：
- 语音模板嵌套导致台词被截断（P0）
- --resume 跨角色错配、operator_data 与任务身份不一致（P0）
- 先验抬高置信度、强标记与关键词双计（P1）
- canon_checker 统计不闭合、未知来源被判 medium（P1）
- data_injector 对畸形 JSON 崩溃（P1）
- 离线时默认时期推断仍联网（P1）
- 话语行为规则缺疑问/命令/威胁（P2）
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import canon_checker  # noqa: E402
import context_annotator  # noqa: E402
import data_injector  # noqa: E402
import game_data_parser  # noqa: E402
import phase_inferrer  # noqa: E402
import pipeline  # noqa: E402
import prts_client  # noqa: E402
import speech_act_analyzer  # noqa: E402


class TestVoiceTemplateParsing:
    """语音台词里的嵌套模板必须按括号配对取值"""

    def test_drname_nested_template_keeps_full_sentence(self):
        raw = "{{VoiceData/word|中文|{{DrName|前缀=Dr.|后缀=}}，这份文件放这里就好。}}"
        text = game_data_parser._clean_voice_line(raw)
        assert text == "博士，这份文件放这里就好。"
        assert "{{" not in text

    def test_nested_template_mid_sentence(self):
        raw = "{{VoiceData/word|中文|谁会想到有一天那个{{DrName|前缀=Dr.}}会站在我面前。}}"
        assert game_data_parser._clean_voice_line(raw) == "谁会想到有一天那个博士会站在我面前。"

    def test_plain_line_unchanged(self):
        raw = "{{VoiceData/word|中文|普通台词，没有模板。}}"
        assert game_data_parser._clean_voice_line(raw) == "普通台词，没有模板。"

    def test_other_template_keeps_visible_text(self):
        raw = "{{VoiceData/word|中文|{{color|#ff0000|警告}}：别过来。}}"
        assert game_data_parser._clean_voice_line(raw) == "警告：别过来。"

    def test_extract_voice_lines_does_not_truncate(self):
        wikitext = "\n".join(
            [
                "|标题1=任命助理",
                "|台词1={{VoiceData/word|中文|{{DrName}}，这份文件放这里就好。}}",
                "|语音1=a",
                "|标题2=交谈1",
                "|台词2={{VoiceData/word|中文|没有模板的句子。}}",
                "|语音2=b",
            ]
        )
        lines = game_data_parser._extract_voice_lines(wikitext)
        assert [line["text"] for line in lines] == ["博士，这份文件放这里就好。", "没有模板的句子。"]

    def test_clean_wikitext_nested_template(self):
        assert game_data_parser.clean_wikitext("前缀{{DrName|前缀=Dr.}}后缀") == "前缀博士后缀"


class TestPhaseConfidence:
    """置信度只能由行内证据决定，先验不得抬档"""

    def test_prior_does_not_promote_weak_keyword(self):
        result = phase_inferrer.infer_phase_ensemble("内战还没结束。", default_phase="babel")
        assert result.phase == "babel"
        assert result.confidence == "medium"

    def test_prior_only_is_low(self):
        result = phase_inferrer.infer_phase_ensemble("今天天气不错。", default_phase="babel")
        assert result.confidence == "low"

    def test_strong_marker_not_double_counted(self):
        result = phase_inferrer.infer_phase_ensemble("巴别塔的事已经结束了。")
        # 只算强标记 2.5，不再叠加同词的关键词 2.0
        assert result.votes["babel"] == pytest.approx(2.5)
        assert result.confidence == "medium"

    def test_strong_marker_plus_chapter_reaches_high(self):
        # 第 8 章《怒号光明》主线现场是切尔诺伯格（chernobog），与「巴别塔」文本并不一致；
        # 真正与「巴别塔」时期一致的活动章节代码是 BB-（巴别塔活动）。
        result = phase_inferrer.infer_phase_ensemble("巴别塔", chapter="BB-ST-1")
        assert result.confidence == "high"

    def test_chapter8_is_chernobog_not_babel(self):
        from constants import chapter_number_to_phase

        assert chapter_number_to_phase(8) == "chernobog"
        assert chapter_number_to_phase(9) == "resurrected"

    def test_content_regex_alone_reaches_high(self):
        result = phase_inferrer.infer_phase_ensemble("魔王重返卡兹戴尔")
        assert result.confidence == "high"

    def test_unknown_without_evidence(self):
        result = phase_inferrer.infer_phase_ensemble("……")
        assert result.phase == "unknown"
        assert result.confidence == "low"

    def test_faction_inference_offline(self):
        result = phase_inferrer.infer_phase_from_faction("巴别塔")
        assert result is not None
        assert result.phase == "babel"
        assert phase_inferrer.infer_phase_from_faction("") is None


class TestPipelineIdentity:
    """输出目录里的数据必须属于本次任务"""

    def _write(self, tmp_path: Path, name: str, payload: dict) -> Path:
        path = tmp_path / name
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_step_completed_rejects_other_character(self, tmp_path):
        self._write(tmp_path, "context.json", {"character": "W", "slug": "w", "annotated_lines": []})
        assert pipeline._step_completed(str(tmp_path), "annotate", "w") is True
        assert pipeline._step_completed(str(tmp_path), "annotate", "te-lei-xi-ya") is False

    def test_operator_identity_reads_name_and_slug(self, tmp_path):
        self._write(tmp_path, "operator_data.json", {"name_zh": "W", "slug": "w"})
        assert pipeline._operator_identity(str(tmp_path)) == ("W", "w")

    def test_operator_identity_missing_file(self, tmp_path):
        assert pipeline._operator_identity(str(tmp_path)) == ("", "")

    def test_step_completed_requires_non_empty_artifact(self, tmp_path):
        (tmp_path / "context.json").write_text("", encoding="utf-8")
        assert pipeline._step_completed(str(tmp_path), "annotate", "w") is False


class TestCanonSummary:
    """canon_checker 的统计必须自洽，未知来源不能算作 medium"""

    def test_unknown_source_is_unknown(self):
        assert canon_checker.rate_source_reliability("某不明来源") == "unknown"
        assert canon_checker.rate_source_reliability("prts_wiki") == "high"

    def test_summary_counts_are_consistent(self, tmp_path):
        source = tmp_path / "knowledge.md"
        source.write_text("**阵营**：巴别塔\n**种族**：萨卡兹", encoding="utf-8")
        claims = canon_checker.extract_canon_claims(source.read_text(encoding="utf-8"), "knowledge.md")
        validated = canon_checker.cross_validate(claims)
        # 同字段合并后条目数 ≤ 原始声明数，summary 必须同时给出两个口径
        assert len(validated) <= len(claims)
        statuses = {v["status"] for v in validated}
        assert statuses <= {"confirmed", "conflicted", "unverified"}


class TestDataInjectorResilience:
    """畸形产物（null / 错误类型）不能让注入器崩溃"""

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"relations": None, "annotated_relations": None, "evolutions": None},
            {"relations": "x", "slices": 3, "temporal_rules": "no"},
            {"relations": [None, 3, {"from": None}], "evolutions": [{"pair": "A", "delta": None}]},
            {"slices": {"babel": None, "early": {"metrics": None}}, "temporal_rules": [{"rule": "x"}]},
        ],
    )
    @pytest.mark.parametrize(
        "formatter",
        [
            data_injector.format_fingerprint,
            data_injector.format_speech_acts,
            data_injector.format_relationships,
            data_injector.format_temporal,
            data_injector.format_context,
        ],
    )
    def test_formatters_never_raise(self, formatter, payload):
        assert isinstance(formatter(payload), str)


class TestOfflineMode:
    """--skip-fetch / ARKNIGHTS_OFFLINE 下不得发网络请求"""

    def test_offline_short_circuits_categories(self, monkeypatch):
        monkeypatch.setenv(prts_client.OFFLINE_ENV, "1")
        prts_client._reset_category_cache()
        called = []
        monkeypatch.setattr(prts_client, "prts_api_get", lambda *a, **k: called.append(1) or {})
        assert prts_client.fetch_page_categories("W") == []
        assert called == []

    def test_category_cache_avoids_repeat_requests(self, monkeypatch):
        monkeypatch.delenv(prts_client.OFFLINE_ENV, raising=False)
        prts_client._reset_category_cache()
        calls = []

        def fake_get(params, timeout=0):
            calls.append(params)
            return {"query": {"pages": {"1": {"categories": [{"title": "分类:巴别塔"}]}}}}

        monkeypatch.setattr(prts_client, "prts_api_get", fake_get)
        assert prts_client.fetch_page_categories("W") == ["巴别塔"]
        assert prts_client.fetch_page_categories("W") == ["巴别塔"]
        assert len(calls) == 1


class TestSpeechActCoverage:
    """常见疑问句/命令句/威胁句必须有标签"""

    def test_question_fallback(self):
        acts = speech_act_analyzer.classify_speech_acts("真的失忆了吗？")
        assert [a["type"] for a in acts] == ["question"]

    def test_directive(self):
        acts = speech_act_analyzer.classify_speech_acts("走吧。")
        assert [a["type"] for a in acts] == ["directive"]

    def test_threat(self):
        acts = speech_act_analyzer.classify_speech_acts("你最好能做到，我拭目以待。")
        assert [a["type"] for a in acts] == ["threat"]

    def test_neutral_line_has_no_act(self):
        assert speech_act_analyzer.classify_speech_acts("今天天气不错。") == []


class TestPhaseDefaultUsesLocalFaction:
    """离线且未预置角色时，用 operator_data 的阵营做本地推断"""

    def test_faction_used_before_network(self, monkeypatch):
        name = "审查用测试干员"
        context_annotator.OPERATOR_DEFAULT_PHASE.pop(name, None)
        monkeypatch.setattr(
            context_annotator,
            "_infer_phase_cached",
            lambda *_a, **_k: pytest.fail("不应走到联网推断"),
        )
        assert context_annotator._get_default_phase(name, {"faction": "巴别塔"}) == "babel"
        context_annotator.OPERATOR_DEFAULT_PHASE.pop(name, None)


class TestContextSchemaValidation:
    """手写 schema 校验要覆盖 v3.7 新字段与 speech_acts 的真实结构"""

    def _payload(self, **line_overrides):
        line = {
            "id": "V001",
            "text": "测试",
            "source": "voice",
            "context": {"phase": "babel", "phase_confidence": "low"},
            "speech_acts": [{"type": "threat", "label": "威胁", "confidence": 0.7}],
        }
        line.update(line_overrides)
        return {
            "character": "W",
            "slug": "w",
            "annotated_lines": [line],
            "stats": {
                "total_lines": 1,
                "source_distribution": {"voice": 1},
                "phase_distribution": {"babel": 1},
            },
        }

    def test_valid_payload_passes(self):
        from shared_utils import validate_context

        assert validate_context(self._payload()) == []

    def test_invalid_confidence_rejected(self):
        from shared_utils import validate_context

        errors = validate_context(self._payload(context={"phase": "babel", "phase_confidence": "HIGH"}))
        assert any("phase_confidence" in e for e in errors)

    def test_string_speech_acts_rejected(self):
        from shared_utils import validate_context

        errors = validate_context(self._payload(speech_acts=["comfort"]))
        assert any("speech_acts" in e for e in errors)


class TestRollbackStaleFiles:
    """回滚到旧版本时，新版本新增的受管文件必须被告知"""

    def test_stale_file_reported(self, tmp_path):
        import version_manager as vm

        skill = tmp_path / "op"
        skill.mkdir()
        (skill / "meta.json").write_text(json.dumps({"name": "B", "version": "v1.0"}), encoding="utf-8")
        (skill / "persona.md").write_text("v1", encoding="utf-8")
        first = vm.backup_version("op", str(tmp_path))

        (skill / "knowledge.md").write_text("v1.1 新增", encoding="utf-8")
        vm.backup_version("op", str(tmp_path))

        result = vm.rollback_version("op", first["version"], str(tmp_path))
        assert result["success"] is True
        assert result["stale_files"] == ["knowledge.md"]
        assert "knowledge.md" in result["note"]
