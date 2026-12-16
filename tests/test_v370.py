#!/usr/bin/env python3
"""
v3.7.0 回归测试 — 阶段推断分层、时序规则门槛、交互复核覆盖面、图摘要、正则安全

覆盖：
  1. 强/弱时期标记分层：通用词（佣兵/战场/行动）不再把整份语料判成 early
  2. infer_phase_ensemble 接入生产：干员默认时期作为先验，单独胜出时置信度 low
  3. annotate_voice_line / annotate_story_line 输出 phase_source / phase_confidence
  4. context.json stats 暴露阶段置信度分布与低置信占比
  5. 低置信占比过半的切片不参与时期对比，并写明跳过原因
  6. --interactive 覆盖语音行与剧情行（low/unknown），非法时期名被拒绝
  7. relationship_graph 输出 summary
  8. analyze_regex_safety 识别重叠选择支（(?:a|aa)+），且不再误报 (ab)+ / (a|b)+

运行方式:
    python3 -m pytest tests/test_v370.py -v
"""

import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).parent.parent / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import context_annotator  # noqa: E402
import phase_inferrer  # noqa: E402
import relationship_graph  # noqa: E402
import temporal_slicer  # noqa: E402
from shared_utils import analyze_regex_safety  # noqa: E402

# ══════════════════════════════════════════════
# 1. 强/弱时期标记分层
# ══════════════════════════════════════════════


class TestPhaseMarkerTiers:
    def test_generic_words_alone_yield_no_cluster_verdict(self):
        """只有通用词（全时期都会出现）时不判时期 —— 旧版这里会给 early"""
        generic = ["佣兵也有佣兵的做法。", "战场上见。", "准备行动。", "矿石病不会等人。"] * 3
        assert phase_inferrer.infer_phase_from_content_cluster(generic) is None

    def test_strong_marker_still_decides(self):
        texts = ["特蕾西娅殿下……", "巴别塔还在的时候。", "王旗在卡兹戴尔升起。"]
        result = phase_inferrer.infer_phase_from_content_cluster(texts)
        assert result is not None and result.phase == "babel"

    def test_weak_marker_does_not_override_strong(self):
        texts = ["佣兵", "战场", "行动", "伦蒂尼姆", "黑冠", "赦罪师"]
        result = phase_inferrer.infer_phase_from_content_cluster(texts)
        assert result is not None and result.phase == "resurrected"


# ══════════════════════════════════════════════
# 2. 多证据融合（先验 vs 证据）
# ══════════════════════════════════════════════


class TestPhaseEnsemble:
    def test_default_phase_alone_is_low_confidence_prior(self):
        result = phase_inferrer.infer_phase_ensemble("嗯哼，随便你怎么想。", default_phase="babel")
        assert result.phase == "babel"
        assert result.confidence == "low"
        assert result.source.startswith("先验归属")

    def test_line_evidence_beats_default_prior(self):
        result = phase_inferrer.infer_phase_ensemble("赦罪师把我带回来了。", default_phase="babel")
        assert result.phase == "resurrected"
        assert result.confidence in ("medium", "high")
        assert "多证据融合" in result.source

    def test_no_evidence_at_all_is_unknown(self):
        result = phase_inferrer.infer_phase_ensemble("……")
        assert result.phase == "unknown" and result.confidence == "low"

    def test_operator_categories_without_faction_is_unknown(self, monkeypatch):
        monkeypatch.setattr(phase_inferrer, "fetch_page_categories", lambda name: ["干员", "近卫干员"])
        result = phase_inferrer.infer_phase_from_operator_categories("某干员")
        assert result is not None and result.phase == "unknown"


# ══════════════════════════════════════════════
# 3. 标注输出阶段来源与置信度
# ══════════════════════════════════════════════


class TestAnnotatePhaseFields:
    def test_voice_line_marks_prior_attribution(self):
        line = {"label": "交谈1", "text": "嗯哼，随便你怎么想。"}
        out = context_annotator.annotate_voice_line(
            line, 0, default_phase="babel", all_voice_texts=["嗯哼，随便你怎么想。"]
        )
        ctx = out["context"]
        assert ctx["phase"] == "babel"
        assert ctx["phase_confidence"] == "low"
        assert "先验归属" in ctx["phase_source"]

    def test_story_line_metadata_phase_is_high(self):
        out = context_annotator.annotate_story_line(
            {"text": "你们想知道在哪里吗？", "phase": "babel", "is_target": True}, 0
        )
        assert out["context"]["phase"] == "babel"
        assert out["context"]["phase_confidence"] == "high"
        assert "剧情元数据" in out["context"]["phase_source"]

    def test_story_line_without_metadata_uses_ensemble(self):
        out = context_annotator.annotate_story_line(
            {"text": "特蕾西娅殿下……", "is_target": True}, 0, default_phase="babel"
        )
        assert out["context"]["phase"] == "babel"
        assert out["context"]["phase_confidence"] in ("medium", "high")

    def test_stats_expose_confidence_distribution(self):
        data = {
            "name_zh": "测试角色",
            "slug": "test-op",
            "voice_lines": [{"label": "交谈1", "text": "嗯哼，随便你怎么想。"}],
            "archives": [],
        }
        ctx = context_annotator.build_context_json(data, [], [])
        stats = ctx["stats"]
        assert stats["phase_confidence_distribution"] == {"low": 1}
        assert stats["phase_low_confidence_ratio"] == 1.0


# ══════════════════════════════════════════════
# 4. 时序规则：默认归属切片不参与对比
# ══════════════════════════════════════════════


def _line(text: str, phase: str, confidence: str, act: str = "state") -> dict:
    return {
        "text": text,
        "source": "voice",
        "context": {"phase": phase, "phase_confidence": confidence},
        "speech_acts": [{"type": act}],
    }


class TestTemporalEligibility:
    def test_low_confidence_ratio_computed(self):
        lines = [_line("a", "early", "low"), _line("b", "early", "high")]
        assert temporal_slicer._low_confidence_ratio(lines) == 0.5

    def test_ineligible_slice_skips_rule_with_reason(self):
        slices = {
            "early": [_line(f"我很累了，想休息。{i}", "early", "low") for i in range(6)],
            "babel": [_line(f"嗯。走吧。{i}", "babel", "high") for i in range(6)],
        }
        metrics = {k: temporal_slicer.compute_slice_metrics(v) for k, v in slices.items()}
        skipped: dict[str, str] = {}
        rules = temporal_slicer.generate_temporal_rules(
            slices, metrics, [{"id": "early"}, {"id": "babel"}], skipped=skipped
        )
        assert rules == []
        assert "early→babel" in skipped
        assert "低置信" in skipped["early→babel"]

    def test_high_confidence_slices_still_generate_rules(self):
        slices = {
            "early": [_line("我我我我我我我我我我我我我我我我我我我我我很高兴。", "early", "high") for _ in range(8)],
            "babel": [_line("嗯。", "babel", "high") for _ in range(8)],
        }
        metrics = {k: temporal_slicer.compute_slice_metrics(v) for k, v in slices.items()}
        rules = temporal_slicer.generate_temporal_rules(slices, metrics, [{"id": "early"}, {"id": "babel"}])
        assert rules, "高置信切片应按原逻辑产出对比规则"


# ══════════════════════════════════════════════
# 5. 交互复核覆盖面
# ══════════════════════════════════════════════


class TestInteractiveCoverage:
    def _story_low(self) -> dict:
        return {
            "id": "S000",
            "text": "随便你怎么想。",
            "source": "story",
            "source_detail": "未标注场景",
            "context": {"phase": "babel", "phase_confidence": "low"},
        }

    def test_story_lines_are_reviewed(self):
        lines = [self._story_low()]
        changed = context_annotator._review_low_confidence_lines(lines, input_fn=lambda _: "resurrected")
        assert changed == 1
        assert lines[0]["context"]["phase"] == "resurrected"
        assert lines[0]["context"]["phase_confidence"] == "high"
        assert lines[0]["context"]["phase_source"] == "用户复核确认"

    def test_chinese_phase_label_accepted(self):
        lines = [self._story_low()]
        context_annotator._review_low_confidence_lines(lines, input_fn=lambda _: "伦蒂尼姆")
        assert lines[0]["context"]["phase"] == "resurrected"

    def test_invalid_phase_rejected(self):
        lines = [self._story_low()]
        changed = context_annotator._review_low_confidence_lines(lines, input_fn=lambda _: "瞎写")
        assert changed == 0
        assert lines[0]["context"]["phase"] == "babel"

    def test_high_confidence_lines_not_prompted(self):
        lines = [
            {
                "id": "V000",
                "text": "……",
                "source": "voice",
                "context": {"phase": "babel", "phase_confidence": "high"},
            }
        ]
        calls: list[str] = []
        changed = context_annotator._review_low_confidence_lines(lines, input_fn=lambda p: calls.append(p) or "")
        assert changed == 0 and calls == []


# ══════════════════════════════════════════════
# 6. 关系图 summary
# ══════════════════════════════════════════════


class TestRelationshipSummary:
    def test_summary_present_and_consistent(self):
        ctx = {
            "character": "W",
            "annotated_lines": [
                {
                    "id": "V000",
                    "text": "博士，早上好。",
                    "source": "voice",
                    "context": {"phase": "babel", "interlocutor": "博士"},
                }
            ],
        }
        graph = relationship_graph.generate_contextual_relationships(ctx)
        summary = graph.get("summary")
        assert isinstance(summary, dict)
        assert summary["edge_count"] == len(graph["annotated_relations"])
        assert sum(summary["by_type"].values()) == summary["edge_count"]
        assert summary["character"] == "W"


# ══════════════════════════════════════════════
# 7. 正则安全：重叠选择支
# ══════════════════════════════════════════════


class TestRegexOverlap:
    @pytest.mark.parametrize(
        "pattern",
        [r"(?:a|aa)+$", r"(a|a)+", r"^(\w|\w\d)+$"],
    )
    def test_overlapping_alternation_flagged(self, pattern):
        assert analyze_regex_safety(pattern), f"{pattern} 应被判为危险"

    @pytest.mark.parametrize(
        "pattern",
        [r"(?:ab|cd)+", r"(ab)+", r"(a|b)+", r"a+", r"^(同样|一样)$"],
    )
    def test_safe_patterns_not_flagged(self, pattern):
        assert analyze_regex_safety(pattern) == [], f"{pattern} 被误判"

    def test_validate_regex_safety_raises(self):
        import canon_checker

        with pytest.raises(ValueError):
            canon_checker._validate_regex_safety(r"(?:a|aa)+$", "test")


# ══════════════════════════════════════════════
# 8. 离线可复现：W 样例的阶段分布
# ══════════════════════════════════════════════


class TestWRuntimeProfile:
    def test_w_voice_lines_all_prior_attributed_not_early(self):
        """W 的语音行不应再被通用词判成 early；无行级证据时归到默认时期并标 low"""
        operator_json = Path(__file__).parent.parent / "operators" / "w" / "operator_data.json"
        if not operator_json.exists():
            pytest.skip("缺少 W 样例数据")
        data = json.loads(operator_json.read_text(encoding="utf-8"))
        ctx = context_annotator.build_context_json(data, [], [])
        phases = ctx["stats"]["phase_distribution"]
        assert "early" not in phases
        assert phases.get("babel", 0) > 0
        assert ctx["stats"]["phase_low_confidence_ratio"] > 0
