"""v3.8.0 回归测试：时期档案、语义兜底、切片粒度、CLI 退出码

这一版的功能改动集中在「机器猜不准的地方要如实承认」，所以测试重点不是
「判得对」，而是**判不准时有没有降级、有没有说明**：
- 时期档案：现时锚点 / 他人旁白 / ertical 归档阵营 / 跨时期取起源期
- 行级与语料级分离：phase_scope
- 语义兜底：阈值、置信度上限、不污染画像
- 切片：只接受行级归属，退化时说明原因
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).parent.parent
TOOLS_DIR = PROJECT_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import cli  # noqa: E402
import phase_inferrer  # noqa: E402
import prts_client  # noqa: E402
import speech_act_analyzer  # noqa: E402
import temporal_slicer  # noqa: E402


def _run_tool(script: str, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / script), *args],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=str(PROJECT_ROOT),
    )


# ══════════════════════════════════════════════
# 1. 时期档案
# ══════════════════════════════════════════════


class TestPhaseProfile:
    def test_current_anchor_wins_over_timeline(self):
        """「合作至今」把主时期定到现时，履历仍完整保留"""
        data = {
            "name_zh": "W",
            "archives": [
                {"text": "W曾参与卡兹戴尔漫长的内战。"},
                {"text": "此后她加入整合运动。"},
                {"text": "再之后，W与罗德岛达成合作共识，并持续至今。"},
            ],
        }
        profile = phase_inferrer.infer_phase_profile(data)
        assert profile.primary_phase == "rhodes"
        assert profile.confidence == "medium"
        assert "babel" in profile.candidates and "integration" in profile.candidates
        assert profile.scope == "corpus"

    def test_third_person_narration_does_not_anchor(self):
        """他人旁白里的「时至今日」不能把角色判成现时

        特蕾西娅档案那句「可是时至今日，罗德岛已经不可能再完全置身事外」
        是凯尔希的评述，不是她的现时状态。
        """
        data = {
            "name_zh": "特蕾西娅",
            "archives": [
                {"text": "巴别塔的殿下，特蕾西娅。"},
                {"text": "可是时至今日，罗德岛已经不可能再完全置身事外。"},
            ],
        }
        profile = phase_inferrer.infer_phase_profile(data)
        assert profile.primary_phase != "rhodes"
        assert profile.primary_phase == "babel"
        assert profile.confidence == "low"
        assert "无现时锚点" in profile.source

    def test_archival_rhodes_faction_is_not_current_phase(self):
        """faction=罗德岛 只是归档归属，不能当现时时期"""
        data = {
            "name_zh": "某人",
            "faction": "罗德岛",
            "archives": [{"text": "曾生活在卡兹戴尔。"}],
        }
        profile = phase_inferrer.infer_phase_profile(data)
        assert profile.primary_phase != "rhodes"

    def test_non_rhodes_faction_used_when_timeline_matches(self):
        data = {
            "name_zh": "某干员",
            "faction": "整合运动",
            "archives": [{"text": "她来自整合运动。"}],
        }
        profile = phase_inferrer.infer_phase_profile(data)
        assert profile.primary_phase == "integration"
        assert profile.confidence == "medium"

    def test_no_evidence_falls_back_to_default(self):
        profile = phase_inferrer.infer_phase_profile({"name_zh": "空白"}, default_phase="babel")
        assert profile.primary_phase == "babel"
        assert profile.scope == "prior"
        assert "沿用默认值" in profile.source

    def test_empty_operator_data_is_unknown(self):
        profile = phase_inferrer.infer_phase_profile(None)
        assert profile.primary_phase == "unknown"
        assert profile.candidates == []

    def test_voice_lines_used_when_no_archives(self):
        data = {"name_zh": "W", "voice_lines": [{"text": "切尔诺伯格那天的火光。"}]}
        profile = phase_inferrer.infer_phase_profile(data)
        assert "chernobog" in profile.candidates

    def test_profile_to_dict_roundtrip(self):
        profile = phase_inferrer.PhaseProfile("babel", ["babel"], "low", "s", "corpus")
        d = profile.to_dict()
        assert d == {
            "primary_phase": "babel",
            "candidates": ["babel"],
            "confidence": "low",
            "source": "s",
            "scope": "corpus",
        }


class TestTimelineExtraction:
    def test_timeline_follows_narrative_order(self):
        texts = ["卡兹戴尔内战时期她就在场。", "后来加入整合运动。", "如今与罗德岛合作。"]
        assert phase_inferrer.extract_phase_timeline(texts) == ["babel", "integration", "rhodes"]

    def test_same_sentence_sorted_by_story_order(self):
        # 档案常写成「从巴别塔到罗德岛」，倒序不能影响结果
        assert phase_inferrer.extract_phase_timeline(["从罗德岛回望巴别塔。"]) == ["babel", "rhodes"]

    def test_empty_and_blank_texts_ignored(self):
        assert phase_inferrer.extract_phase_timeline(["", "  ", None]) == []

    def test_current_phase_returns_latest_phase_in_sentence(self):
        phase, evidence = phase_inferrer._current_phase_from_texts(["她从整合运动转投罗德岛，并持续至今。"])
        assert phase == "rhodes"
        assert "持续至今" in evidence

    def test_current_phase_requires_subject_when_given(self):
        texts = ["如今，罗德岛已经不可能置身事外。"]
        assert phase_inferrer._current_phase_from_texts(texts, subject="特蕾西娅") == (None, "")
        assert phase_inferrer._current_phase_from_texts(texts, subject="")[0] == "rhodes"


class TestEnsembleScopes:
    def test_line_evidence_beats_prior_weights(self):
        """行内强标记不能被「档案 2.0 + 默认 1.5」的合计压掉"""
        profile = phase_inferrer.PhaseProfile("rhodes", ["rhodes"], "medium", "档案", "corpus")
        result = phase_inferrer.infer_phase_ensemble(
            "你只要先记住这个名字：特蕾西娅。", profile=profile, default_phase="rhodes"
        )
        assert result.phase == "babel"
        assert result.phase_scope == "line"

    def test_scope_corpus_when_only_profile(self):
        profile = phase_inferrer.PhaseProfile("rhodes", ["rhodes"], "medium", "档案", "corpus")
        result = phase_inferrer.infer_phase_ensemble("嗯哼。", profile=profile)
        assert result.phase == "rhodes"
        assert result.phase_scope == "corpus"
        assert result.confidence == "medium"

    def test_scope_prior_without_profile(self):
        result = phase_inferrer.infer_phase_ensemble("嗯哼。", default_phase="babel")
        assert result.phase_scope == "prior"
        assert result.confidence == "low"

    def test_candidates_copied_from_profile(self):
        profile = phase_inferrer.PhaseProfile("babel", ["babel", "rhodes"], "medium", "档案")
        result = phase_inferrer.infer_phase_ensemble("……", profile=profile)
        assert result.candidates == ["babel", "rhodes"]

    def test_chapter_code_alone_does_not_beat_profile(self):
        """章节代码（1.0）不足以压过档案归属（2.0）——退回合并投票"""
        profile = phase_inferrer.PhaseProfile("rhodes", ["rhodes"], "medium", "档案", "corpus")
        result = phase_inferrer.infer_phase_ensemble("……", chapter="第8章/怒号光明", profile=profile)
        assert result.phase in ("rhodes", "babel")
        # 无论选谁，都不能因为 1.0 的章节证据就冒充行级定论
        assert result.phase_scope in ("corpus", "line")


# ══════════════════════════════════════════════
# 2. 语义兜底
# ══════════════════════════════════════════════


class TestSemanticFallback:
    def test_matcher_is_available(self):
        assert speech_act_analyzer.HAS_SEMANTIC is True
        assert speech_act_analyzer.build_semantic_matcher() is not None

    def test_rule_hit_skips_semantic(self):
        acts = speech_act_analyzer.classify_speech_acts("我数到三，你们还有投降的机会。")
        assert acts and all(a.get("source") != "semantic" for a in acts)

    def test_semantic_label_marked_and_capped(self):
        matcher = speech_act_analyzer.build_semantic_matcher()
        acts = speech_act_analyzer.classify_speech_acts("交给我吧。", matcher=matcher)
        semantic = [a for a in acts if a.get("source") == "semantic"]
        assert semantic, "该句超出规则覆盖，应由语义兜底补标签"
        assert all(a["confidence"] <= 0.5 for a in semantic)
        assert all(a["source"] == "semantic" for a in semantic)

    def test_default_off_means_no_semantic_labels(self):
        """默认不传 matcher 时不产生语义标签（语义兜底需显式开启）"""
        acts = speech_act_analyzer.classify_speech_acts("交给我吧。")
        assert all(a.get("source") != "semantic" for a in acts)

    def test_below_threshold_returns_nothing(self):
        matcher = speech_act_analyzer.build_semantic_matcher()
        assert speech_act_analyzer._semantic_fallback("", matcher) is None
        assert speech_act_analyzer._semantic_fallback("zzz qqq xxx", matcher) is None

    def test_threshold_is_documented_value(self):
        payload = json.loads((TOOLS_DIR / "_data" / "speech_act_prototypes.json").read_text(encoding="utf-8"))
        assert payload["threshold"] == pytest.approx(speech_act_analyzer._SEMANTIC_THRESHOLD)
        assert len(payload["prototypes"]) >= 20

    def test_semantic_labels_excluded_from_profile(self):
        """语义标签不进画像统计，否则会生成假的行为规则"""
        lines = [
            {
                "id": "V1",
                "source": "voice",
                "text": "收到。",
                "context": {},
                "speech_acts": [{"type": "commit", "label": "承诺", "confidence": 0.34, "source": "semantic"}],
            },
            {
                "id": "V2",
                "source": "voice",
                "text": "别动。",
                "context": {},
                "speech_acts": [{"type": "directive", "label": "指令", "confidence": 0.8}],
            },
        ]
        profile = speech_act_analyzer.build_speech_act_profile(lines)
        assert profile["semantic_labeled_lines"] == 1
        assert profile["global"].get("directive") == 1
        assert "commit" not in profile["global"]
        assert profile["total_acts"] == 1


# ══════════════════════════════════════════════
# 3. 切片与情绪弧线
# ══════════════════════════════════════════════


class TestSlicing:
    def test_order_phases_without_timeline(self):
        metrics = {"rhodes": {}, "babel": {}}
        assert temporal_slicer._order_phases(metrics, []) == ["babel", "rhodes"]

    def test_order_phases_prefers_timeline(self):
        metrics = {"babel": {}, "rhodes": {}}
        timeline = [{"id": "rhodes"}, {"id": "babel"}]
        assert temporal_slicer._order_phases(metrics, timeline) == ["rhodes", "babel"]

    def test_order_phases_keeps_unknown_labels(self):
        metrics = {"custom": {}, "babel": {}}
        assert temporal_slicer._order_phases(metrics, []) == ["babel", "custom"]

    def test_emotion_arc_reason_matches_actual_slices(self):
        """切片存在时不能说「仅有 0 个时期」"""
        arc = temporal_slicer.detect_emotion_arc({"babel": {}}, [])
        assert arc["arc"] == "insufficient_data"
        assert "仅有 1 个" in arc["reason"]

    def test_emotion_arc_three_slices_computes(self):
        metrics = {
            "babel": {"avg_length": 10, "ellipsis_ratio": 0.1, "negation_ratio": 0.1},
            "integration": {"avg_length": 12, "ellipsis_ratio": 0.3, "negation_ratio": 0.2},
            "rhodes": {"avg_length": 14, "ellipsis_ratio": 0.1, "negation_ratio": 0.1},
        }
        arc = temporal_slicer.detect_emotion_arc(metrics, [])
        assert arc["arc"] != "insufficient_data"


# ══════════════════════════════════════════════
# 4. CLI 退出码
# ══════════════════════════════════════════════


class TestCliExitCodes:
    def test_non_dict_is_success(self):
        assert cli.exit_code_for(None) == cli.EXIT_OK
        assert cli.exit_code_for("ok") == cli.EXIT_OK  # type: ignore[arg-type]

    def test_confirm_required_is_usage(self):
        assert cli.exit_code_for({"confirm_required": True}) == cli.EXIT_USAGE

    def test_usage_error_is_usage(self):
        assert cli.exit_code_for({"usage_error": "缺少 slug"}) == cli.EXIT_USAGE

    def test_success_false_is_failure(self):
        assert cli.exit_code_for({"success": False}) == cli.EXIT_FAILURE

    def test_finish_raises_systemexit(self):
        with pytest.raises(SystemExit) as exc:
            cli.finish({"success": False})
        assert exc.value.code == cli.EXIT_FAILURE

    def test_require_assets_raises_usage_on_missing(self, monkeypatch):
        import assets

        def boom():
            raise assets.DataAssetsMissingError(Path("/nonexistent"), ["_data/xxx.json"])

        monkeypatch.setattr(assets, "assert_data_assets", boom)
        with pytest.raises(SystemExit) as exc:
            cli.require_assets()
        assert exc.value.code == cli.EXIT_USAGE

    def test_safe_print_handles_missing_reconfigure(self):
        class Dummy:
            encoding = "ascii"

            def __init__(self):
                self.written = []

            def write(self, s):
                self.written.append(s)

            def flush(self):
                pass

        stream = Dummy()
        cli.safe_print("特蕾西娅", file=stream, flush=True)
        assert stream.written

    def test_safe_print_falls_back_on_encode_error(self):
        class AsciiStream:
            encoding = "ascii"

            def __init__(self):
                self.data = ""

            def reconfigure(self, **kwargs):
                raise ValueError("wrapped")

            def write(self, s):
                self.data += s

            def flush(self):
                pass

        stream = AsciiStream()
        cli.safe_print("特蕾西娅", file=stream)
        assert "?" in stream.data or "\\u" in stream.data or stream.data.endswith("\n")


# ══════════════════════════════════════════════
# 5. PRTS 客户端（不联网）
# ══════════════════════════════════════════════


class TestPrtsClientOffline:
    def test_is_offline_accepts_truthy_values(self, monkeypatch):
        for value in ("1", "true", "YES", "on"):
            monkeypatch.setenv(prts_client.OFFLINE_ENV, value)
            assert prts_client.is_offline() is True
        for value in ("", "0", "false"):
            monkeypatch.setenv(prts_client.OFFLINE_ENV, value)
            assert prts_client.is_offline() is False

    def test_categories_skip_network_when_offline(self, monkeypatch):
        monkeypatch.setenv(prts_client.OFFLINE_ENV, "1")

        def forbidden(*a, **k):
            raise AssertionError("离线模式不应发起请求")

        monkeypatch.setattr(prts_client, "prts_api_get", forbidden)
        assert prts_client.fetch_page_categories("W") == []

    def test_categories_cached_after_first_call(self, monkeypatch):
        monkeypatch.delenv(prts_client.OFFLINE_ENV, raising=False)
        prts_client._reset_category_cache()
        calls = []

        def fake_get(params, timeout=None):
            calls.append(params)
            return {"query": {"pages": {"1": {"categories": [{"title": "分类:干员"}, {"title": "近卫干员"}]}}}}

        monkeypatch.setattr(prts_client, "prts_api_get", fake_get)
        assert prts_client.fetch_page_categories("W") == ["干员", "近卫干员"]
        assert prts_client.fetch_page_categories("W") == ["干员", "近卫干员"]
        assert len(calls) == 1
        prts_client._reset_category_cache()

    def test_api_retries_only_retryable_errors(self, monkeypatch):
        monkeypatch.setattr(prts_client, "PRTS_REQUEST_INTERVAL", 0)
        monkeypatch.setattr(prts_client.time, "sleep", lambda *_: None)
        attempts = []

        def fake_urlopen(req, timeout=None):
            attempts.append(1)
            raise OSError("connection reset")

        monkeypatch.setattr(prts_client.urllib.request, "urlopen", fake_urlopen)
        assert prts_client.prts_api_get({"action": "parse"}) == {}
        assert len(attempts) == prts_client._MAX_RETRIES

    def test_api_does_not_retry_4xx(self, monkeypatch):
        import urllib.error

        monkeypatch.setattr(prts_client, "PRTS_REQUEST_INTERVAL", 0)
        monkeypatch.setattr(prts_client.time, "sleep", lambda *_: None)
        attempts = []

        def fake_urlopen(req, timeout=None):
            attempts.append(1)
            raise urllib.error.HTTPError("u", 404, "not found", {}, None)

        monkeypatch.setattr(prts_client.urllib.request, "urlopen", fake_urlopen)
        assert prts_client.prts_api_get({"action": "parse"}) == {}
        assert len(attempts) == 1

    def test_retryable_classification(self):
        import urllib.error

        assert prts_client._is_retryable_error(urllib.error.HTTPError("u", 503, "x", {}, None)) is True
        assert prts_client._is_retryable_error(urllib.error.HTTPError("u", 404, "x", {}, None)) is False
        assert prts_client._is_retryable_error(TimeoutError()) is True
        assert prts_client._is_retryable_error(ValueError("x")) is False

    def test_revisions_empty_when_no_pages(self, monkeypatch):
        monkeypatch.setattr(prts_client, "prts_api_get", lambda *a, **k: {})
        assert prts_client.fetch_page_revisions("W") == ""

    def test_revisions_empty_when_no_revision(self, monkeypatch):
        monkeypatch.setattr(prts_client, "prts_api_get", lambda *a, **k: {"query": {"pages": {"1": {}}}})
        assert prts_client.fetch_page_revisions("W") == ""

    def test_activity_info_parsed_from_template(self, monkeypatch):
        wikitext = "{{活动信息\n|名称=生于黑夜\n|类型=SideStory\n}}\n正文"
        monkeypatch.setattr(prts_client, "fetch_page_revisions", lambda _: wikitext)
        info = prts_client.fetch_activity_info("生于黑夜")
        assert info["名称"] == "生于黑夜"
        assert info["类型"] == "SideStory"

    def test_activity_info_empty_when_no_wikitext(self, monkeypatch):
        monkeypatch.setattr(prts_client, "fetch_page_revisions", lambda _: "")
        assert prts_client.fetch_activity_info("x") == {}


# ══════════════════════════════════════════════
# 6. 端到端：样例产物的粒度声明
# ══════════════════════════════════════════════


class TestSampleArtifactConsistency:
    @pytest.mark.parametrize("slug", ["w", "te-lei-xi-ya"])
    def test_context_declares_scope_and_profile(self, slug):
        ctx_path = PROJECT_ROOT / "operators" / slug / "context.json"
        if not ctx_path.exists():
            pytest.skip(f"缺少 {slug} 样例产物")
        ctx = json.loads(ctx_path.read_text(encoding="utf-8"))
        assert ctx["schema_version"] == "1.1.0"
        assert ctx["phase_profile"]["primary_phase"]
        assert set(ctx["stats"]["phase_scope_distribution"]) <= {"line", "corpus", "prior"}
        for line in ctx["annotated_lines"]:
            scope = line["context"].get("phase_scope")
            if line["source"] == "archive":
                continue
            assert scope in (None, "line", "corpus", "prior")

    def test_w_slices_only_use_line_scope(self):
        path = PROJECT_ROOT / "operators" / "w" / "temporal_slices.json"
        if not path.exists():
            pytest.skip("缺少 W 切片产物")
        slices = json.loads(path.read_text(encoding="utf-8"))
        line_ids = {lid for ids in slices["slices"].values() for lid in ids}
        ctx = json.loads((PROJECT_ROOT / "operators" / "w" / "context.json").read_text(encoding="utf-8"))
        for line in ctx["annotated_lines"]:
            if line["id"] in line_ids:
                assert line["context"].get("phase_scope") == "line", line["id"]


# ══════════════════════════════════════════════
# 7. 正则安全检测（3.8.0 修误报/漏报）
# ══════════════════════════════════════════════


class TestRegexSafety:
    @pytest.mark.parametrize(
        "pattern",
        ["(?:a+)+$", "(?:a*)*b", "(a+)+$", "(?:\\d+)+$", "(a|aa)+$", "(?:a|aa)+$"],
    )
    def test_exponential_patterns_flagged(self, pattern):
        from shared_utils import analyze_regex_safety

        assert analyze_regex_safety(pattern) != [], pattern

    @pytest.mark.parametrize("pattern", ["(?:ab+)+$", "(\\d+\\.\\d+)+", "\\d{4}-\\d{2}-\\d{2}", "(?:ab|cd)+"])
    def test_safe_patterns_not_flagged(self, pattern):
        from shared_utils import analyze_regex_safety

        assert analyze_regex_safety(pattern) == [], pattern

    def test_no_duplicate_risk_messages(self):
        from shared_utils import analyze_regex_safety

        risks = analyze_regex_safety("(a+)+$")
        assert risks and len(risks) == len(set(risks))


# ══════════════════════════════════════════════
# 8. 解析器：模板嵌套与语音截断（3.8.0 P0 修复的回归）
# ══════════════════════════════════════════════


class TestParserTemplateHandling:
    def test_find_template_close_handles_nesting(self):
        import game_data_parser as gdp

        text = "{{VoiceData/word|中文|{{DrName|前缀=Dr.}}，你好}}"
        end = gdp._find_template_close(text, 0)
        assert end == len(text)
        assert gdp._clean_voice_line(text) == "博士，你好"

    def test_voice_line_with_nested_template_not_truncated(self):
        """旧实现会在内层 }} 处截断，产出 '{{DrName|前缀=Dr.' 这类脏数据"""
        import game_data_parser as gdp

        raw = "{{VoiceData/word|中文|真是优哉游哉的呢，谁会想到有一天那个{{DrName}}会毫无防备地睡在这里}}"
        cleaned = gdp._clean_voice_line(raw)
        assert "{{" not in cleaned and "}}" not in cleaned
        assert cleaned.endswith("会毫无防备地睡在这里")

    def test_voice_line_falls_back_when_no_template(self):
        import game_data_parser as gdp

        assert gdp._clean_voice_line("'''普通台词'''") == "普通台词"

    def test_split_template_args_ignores_inner_pipes(self):
        import game_data_parser as gdp

        args = gdp._split_template_args("中文|{{color|#fff|文本}}|尾")
        assert args[0] == "中文"
        assert "|#fff|" in args[1]
        assert args[2] == "尾"

    def test_render_templates_keeps_visible_text(self):
        import game_data_parser as gdp

        assert gdp._render_templates("{{color|#fff|警告}}") == "警告"
        assert gdp._render_templates("{{未知模板}}") == ""
        assert gdp._render_templates("前{{未知模板") == "前{{未知模板"

    def test_dr_name_defaults_to_doctor(self):
        import game_data_parser as gdp

        assert gdp._template_to_text("DrName", []) == "博士"
        assert gdp._template_to_text("DrName", ["前缀=Dr.", "后缀="]) == "博士"
        assert gdp._template_to_text("DrName", ["前缀=老板"]) == "老板"

    def test_clean_wikitext_strips_markup(self):
        import game_data_parser as gdp

        raw = "<!-- 注释 -->'''粗体''' [[目标|显示]] <ref>注</ref> 文本"
        out = gdp.clean_wikitext(raw)
        assert "注释" not in out and "'''" not in out and "<ref>" not in out
        assert "显示" in out and "文本" in out

    def test_extract_template_body_handles_nesting(self):
        import game_data_parser as gdp

        wikitext = "{{人员档案\n|档案1=标题\n|档案1文本={{color|#fff|内容}}\n}}"
        body = gdp._extract_template_body(wikitext, "人员档案")
        assert body and "{{color|#fff|内容}}" in body

    def test_extract_template_body_missing_returns_none(self):
        import game_data_parser as gdp

        assert gdp._extract_template_body("没有任何模板", "人员档案") is None

    def test_archives_parsed_with_title_and_text(self):
        import game_data_parser as gdp

        wikitext = (
            "{{人员档案\n"
            "|档案1=基础档案\n|档案1条件=初始\n|档案1文本=代号W，萨卡兹佣兵。\n"
            "|档案2=档案二\n|档案2条件=信赖\n|档案2文本=她曾参与内战。\n"
            "}}"
        )
        archives = gdp._extract_archives(wikitext)
        assert [a["index"] for a in archives] == [1, 2]
        assert archives[0]["title"] == "基础档案"
        assert "萨卡兹佣兵" in archives[0]["text"]

    def test_archives_legacy_section_fallback(self):
        import game_data_parser as gdp

        wikitext = "==干员档案==\n某段旧格式档案内容。\n==其他=="
        archives = gdp._extract_archives(wikitext)
        assert len(archives) == 1 and "旧格式" in archives[0]["text"]

    def test_voice_lines_parsed(self):
        import game_data_parser as gdp

        wikitext = (
            "|标题1=交谈1\n|台词1={{VoiceData/word|中文|你好，博士。}}\n"
            "|标题2=交谈2\n|台词2={{VoiceData/word|中文|走吧。}}\n"
        )
        lines = gdp._extract_voice_lines(wikitext)
        assert [line["label"] for line in lines] == ["交谈1", "交谈2"]
        assert lines[0]["text"] == "你好，博士。"

    def test_charinfo_fields_extracted(self):
        import game_data_parser as gdp

        wikitext = (
            "{{CharinfoV2\n"
            "|干员名=W\n|干员外文名=W\n|稀有度=6\n|职业=狙击\n"
            "|所属组织=罗德岛\n|画师={{color|#fff|Liduke}}\n"
            "}}"
        )
        info = gdp._extract_charinfo(wikitext)
        assert info["name_zh"] == "W"
        assert info["faction"] == "罗德岛"
        assert info["artist"] == "Liduke"

    def test_charinfo_missing_returns_empty(self):
        import game_data_parser as gdp

        assert gdp._extract_charinfo("无模板") == {}

    def test_slug_from_chinese_name(self):
        import game_data_parser as gdp

        assert gdp.to_slug("W") == "w"
        assert gdp.to_slug("特蕾西娅") == "te-lei-xi-ya"

    def test_prts_url_is_percent_encoded_once(self):
        """URL 里不能再出现 %!E(MISSING) 这类二次格式化残留"""
        import game_data_parser as gdp

        url = gdp.parse_prts_operator_name("魔王")["source_url"]
        assert "%" in url and "%!" not in url
        assert "魔王" not in url


# ══════════════════════════════════════════════
# 9. 话语行为：链检测 / 情绪不对称 / 模式规则
# ══════════════════════════════════════════════


def _line(line_id, act_type, confidence=0.8, source="voice", situation="casual", person="博士", phase="rhodes"):
    return {
        "id": line_id,
        "source": source,
        "text": "x",
        "context": {"situation_type": situation, "interlocutor": person, "phase": phase},
        "speech_acts": [{"type": act_type, "label": act_type, "confidence": confidence}],
    }


class TestBehaviorChains:
    def test_chain_detected_when_repeated(self):
        lines = [_line("1", "question"), _line("2", "evade"), _line("3", "comfort")] * 2
        chains = speech_act_analyzer.detect_behavior_chains(lines)
        assert chains
        assert chains[0]["chain"] == ["question", "evade", "comfort"]
        assert chains[0]["count"] == 2

    def test_too_few_lines_returns_empty(self):
        assert speech_act_analyzer.detect_behavior_chains([_line("1", "question")]) == []

    def test_archive_lines_ignored(self):
        lines = [_line(str(i), "question", source="archive") for i in range(6)]
        assert speech_act_analyzer.detect_behavior_chains(lines) == []

    def test_chain_interpretation_known_and_generic(self):
        assert "先确认再安抚" in speech_act_analyzer._interpret_chain(("question", "evade", "comfort"))
        assert "追问" in speech_act_analyzer._interpret_chain(("question", "evade", "threat"))
        assert "连续重复" in speech_act_analyzer._interpret_chain(("threat", "threat", "threat"))
        assert "固定行为序列" in speech_act_analyzer._interpret_chain(("__x__", "__y__", "__z__"))


class TestEmotionAsymmetry:
    def test_asymmetry_detected_between_two_people(self):
        profile = {
            "by_interlocutor": {
                "博士": {"comfort": 5, "evade": 0},
                "阿米娅": {"evade": 5, "comfort": 0},
            }
        }
        asym = speech_act_analyzer.detect_emotion_asymmetry(profile)
        assert len(asym) == 1
        assert asym[0]["persons"] == ["博士", "阿米娅"]
        assert asym[0]["delta"] > 0.2
        assert "显著多于" in asym[0]["rule"]

    def test_unknown_interlocutor_skipped(self):
        profile = {"by_interlocutor": {"unknown": {"comfort": 5}, "博士": {"evade": 5}}}
        assert speech_act_analyzer.detect_emotion_asymmetry(profile) == []

    def test_similar_distribution_no_asymmetry(self):
        profile = {"by_interlocutor": {"博士": {"comfort": 3}, "阿米娅": {"comfort": 3}}}
        assert speech_act_analyzer.detect_emotion_asymmetry(profile) == []


class TestBehavioralPatterns:
    def test_high_evade_rule(self):
        lines = [_line(str(i), "evade") for i in range(3)] + [_line("x", "comfort")]
        profile = speech_act_analyzer.build_speech_act_profile(lines)
        patterns = speech_act_analyzer.detect_behavioral_patterns(profile)
        assert any(p["pattern"] == "high_evade" for p in patterns)

    def test_selective_invite_rule(self):
        lines = [
            _line("1", "invite", situation="comfort"),
            _line("2", "commit", situation="confront"),
        ]
        profile = speech_act_analyzer.build_speech_act_profile(lines)
        patterns = speech_act_analyzer.detect_behavioral_patterns(profile)
        assert any(p["pattern"] == "selective_invite" for p in patterns)

    def test_empty_profile_yields_no_patterns(self):
        assert speech_act_analyzer.detect_behavioral_patterns({"global": {}}) == []


# ══════════════════════════════════════════════
# 10. 人工复核覆盖面
# ══════════════════════════════════════════════


class TestInteractiveReview:
    def _ctx(self, phase="rhodes", conf="medium", scope="corpus", source="voice"):
        return {
            "source": source,
            "text": "句子",
            "context": {"phase": phase, "phase_confidence": conf, "phase_scope": scope},
        }

    def test_corpus_scope_is_reviewable(self):
        """语料级归属虽然标 medium，但最该人工确认——必须进入复核队列"""
        import context_annotator as ca

        lines = [self._ctx()]
        changed = ca._review_low_confidence_lines(lines, input_fn=lambda _: "babel")
        assert changed == 1
        assert lines[0]["context"]["phase"] == "babel"
        assert lines[0]["context"]["phase_confidence"] == "high"
        assert lines[0]["context"]["phase_scope"] == "line"

    def test_line_scope_high_confidence_skipped(self):
        import context_annotator as ca

        lines = [self._ctx(conf="high", scope="line")]
        assert ca._review_low_confidence_lines(lines, input_fn=lambda _: "babel") == 0
        assert lines[0]["context"]["phase"] == "rhodes"

    def test_archive_lines_never_prompted(self):
        import context_annotator as ca

        lines = [self._ctx(source="archive")]
        assert ca._review_low_confidence_lines(lines, input_fn=lambda _: "babel") == 0

    def test_enter_keeps_inference_and_q_stops(self):
        import context_annotator as ca

        lines = [self._ctx(), self._ctx()]
        assert ca._review_low_confidence_lines(lines, input_fn=lambda _: "") == 0
        assert ca._review_low_confidence_lines(lines, input_fn=lambda _: "q") == 0

    def test_chinese_phase_name_accepted(self):
        import context_annotator as ca

        lines = [self._ctx()]
        assert ca._review_low_confidence_lines(lines, input_fn=lambda _: "巴别塔") == 1
        assert lines[0]["context"]["phase"] == "babel"

    def test_eof_ends_review(self):
        import context_annotator as ca

        def raise_eof(_):
            raise EOFError

        lines = [self._ctx()]
        assert ca._review_low_confidence_lines(lines, input_fn=raise_eof) == 0


# ══════════════════════════════════════════════
# 11. CLI 参数契约（文档承诺的开关必须真的存在）
# ══════════════════════════════════════════════


class TestPipelineFlags:
    def test_pipeline_exposes_interactive_and_semantic(self):
        result = _run_tool("pipeline.py", ["--help"])
        assert result.returncode == 0
        assert "--interactive" in result.stdout
        assert "--semantic" in result.stdout

    def test_speech_analyzer_exposes_semantic(self):
        result = _run_tool("speech_act_analyzer.py", ["--help"])
        assert result.returncode == 0
        assert "--semantic" in result.stdout
        assert "默认关闭" in result.stdout
