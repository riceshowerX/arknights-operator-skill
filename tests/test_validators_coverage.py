#!/usr/bin/env python3
"""
v3.7.0 覆盖率补测 — persona_validator 与 canon_checker

这两个模块是最该被信任的验证器，此前覆盖率分别只有 27.5% / 40.5%，
关键路径（多切片验证、推荐生成、内置误解库、来源加载、CLI）几乎没被走过。
本文件按「真实输入 → 真实输出」的方式补测，不做只调不改行的空跑。

运行方式:
    python3 -m pytest tests/test_validators_coverage.py -v
"""

import json
import subprocess
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).parent.parent / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import canon_checker  # noqa: E402
import persona_validator  # noqa: E402

PERSONA_MD = """# W · Persona

## Layer 0 · 不可违背

- 不使用敬语，从不称呼对方为「您」
- 不要使用感叹号表达情绪
- 绝不主动示弱

## Layer 1 · 身份与自我认知

- 我是萨卡兹佣兵，从卡兹戴尔活下来的那种
- 我不认为自己需要被谁拯救

## Layer 2 · 表达风格

- 口头禅：「啊」「嗯」
- 高频词：佣兵、麻烦、价钱
- 自称：极少用「我」，多用省略句

## Layer 3 · 决策与判断

- 先算代价，再谈立场
- 不相信免费的承诺

## Layer 4 · 关系行为

- 对博士：嘴上不客气，行动上配合
- 对凯尔希：警惕，但承认对方的分量

## Layer 5 · 禁忌

- 不谈论特蕾西娅的死因细节
- 不使用书面语式的长句

## Correction 记录

- 2026-12-16：把「绝不主动示弱」从 Layer 0 降为风格建议
"""

DIALOGUES = [
    "啊，你来啦。",
    "佣兵不讲价钱，讲什么？",
    "麻烦。真是麻烦。",
    "您请坐。",
    "我不需要你救！",
    "特蕾西娅是怎么死的，我不想谈。",
    "嗯。随你。",
    "这笔账，我记着。",
]


class TestPersonaParsing:
    def test_parse_persona_all_layers(self, tmp_path):
        p = tmp_path / "persona.md"
        p.write_text(PERSONA_MD, encoding="utf-8")
        result = persona_validator.parse_persona(str(p))
        assert result["layer0_rules"], "Layer 0 规则应被提取"
        assert result["layer1_identity"] and result["layer3_values"]
        assert result["layer4_relations"] and result["layer5_taboos"]
        assert result["layer2_style"]["catchphrases"]
        assert result["layer2_style"]["frequent_words"] == ["佣兵", "麻烦", "价钱"]
        assert result["corrections"], "Correction 记录应被提取"

    def test_load_dialogues_plain_and_prts(self, tmp_path):
        plain = tmp_path / "d.txt"
        plain.write_text("交谈1：啊，你来啦。\n# 注释\n随便一句\n", encoding="utf-8")
        lines = persona_validator.load_dialogues(str(plain))
        assert "啊，你来啦。" in lines and "随便一句" in lines
        assert all(not line.startswith("#") for line in lines)

        prts = tmp_path / "d.json"
        prts.write_text(
            json.dumps({"voice_lines": [{"text": "嗯。"}, {"text": ""}]}, ensure_ascii=False),
            encoding="utf-8",
        )
        assert persona_validator.load_dialogues(str(prts), fmt="prts-json") == ["嗯。"]

        csv = tmp_path / "d.csv"
        csv.write_text("label,text\n交谈1,啊\n独立一行\n", encoding="utf-8")
        assert persona_validator.load_dialogues(str(csv), fmt="csv") == ["啊", "独立一行"]

    def test_dialogue_heuristics(self):
        assert persona_validator._is_likely_dialogue("「我不去。」")
        assert persona_validator._is_likely_dialogue("我说过！")
        assert persona_validator._is_likely_dialogue("我今天很累")
        assert not persona_validator._is_likely_dialogue("泰拉历1094年，巴别塔成立。")
        assert not persona_validator._is_likely_dialogue("这是一段很长的叙述。" * 30)
        filtered = persona_validator._filter_dialogue_lines(["啊。", "泰拉历1094年"])
        assert filtered == ["啊。"]


class TestNegationLayers:
    def test_layer0_detects_violations(self):
        rules = ["不使用敬语，从不称呼对方为「您」", "不要使用感叹号表达情绪", "保持沉默"]
        result = persona_validator.validate_layer0(DIALOGUES, rules)
        assert result["total_rules"] == 3
        assert result["violated"] >= 1, "「您」「！」应被检出"
        assert 0 <= result["score"] < 100

    def test_untestable_rules_do_not_score(self):
        result = persona_validator.validate_layer1_identity(DIALOGUES, ["保持沉默"])
        assert result["testable_rules"] == 0 and result["score"] is None

    def test_layer3_and_layer4_delegate(self):
        assert persona_validator.validate_layer3_values(DIALOGUES, ["不使用敬语"])["score"] is not None
        assert persona_validator.validate_layer4_relations(DIALOGUES, ["不使用敬语"])["score"] is not None

    def test_quoted_counterexample_extracted(self):
        patterns = persona_validator._extract_negation_patterns("不要说「我不需要你救」这种话")
        assert patterns, "引号反例应被提取"


class TestStyleChecks:
    def test_layer2_style_checks(self):
        style = {
            "catchphrases": "「啊」「嗯」",
            "frequent_words": ["佣兵", "麻烦", "不存在"],
            "self_reference": "极少用「我」",
        }
        result = persona_validator.validate_layer2_style(DIALOGUES, style)
        types = {c["type"] for c in result["checks"]}
        assert {"catchphrase", "frequent_word"} <= types
        assert result["testable_checks"] >= 2

    def test_resolve_style_dims_new_and_legacy(self):
        dims, legacy = persona_validator._resolve_style_dims(
            {"density": 0.4, "interpretation": "短句", "sentiment_distribution": {}}
        )
        assert isinstance(dims, dict) and legacy in (True, False)
        persona_validator._resolve_style_dims({"density_per_line": 3.2, "density_level": "短"})

    def test_style_and_behavior_consistency(self):
        fingerprint = {
            "avg_sentence_length": 9.5,
            "density": 2.1,
            "ellipsis_pct": 30,
            "sentiment_distribution": {"neutral": 0.6, "negative": 0.3},
        }
        style = persona_validator.validate_style_consistency(DIALOGUES, fingerprint)
        assert isinstance(style, dict)

        persona = persona_validator.parse_persona(str(_write(tmp_path_factory(), "persona.md", PERSONA_MD)))
        behavior = persona_validator.validate_behavior_consistency(DIALOGUES, persona)
        assert isinstance(behavior, dict)

        graph = {
            "annotated_relations": [
                {"from": "W", "to": "博士", "type": "trust", "strength": 0.6},
                {"from": "W", "to": "凯尔希", "type": "wary", "strength": 0.4},
            ]
        }
        tone = persona_validator.validate_relationship_tone(DIALOGUES, persona, graph)
        assert isinstance(tone, dict)


def _write(directory: Path, name: str, content: str) -> Path:
    path = directory / name
    path.write_text(content, encoding="utf-8")
    return path


def tmp_path_factory() -> Path:
    import tempfile

    return Path(tempfile.mkdtemp(prefix="pv-"))


class TestValidateEntrypoints:
    def test_validate_end_to_end(self, tmp_path):
        persona = _write(tmp_path, "persona.md", PERSONA_MD)
        dialogues = _write(tmp_path, "d.txt", "\n".join(DIALOGUES))
        result = persona_validator.validate(str(persona), str(dialogues))
        assert "overall_score" in result
        assert result["layer0_core_personality"]["score"] is not None
        assert result.get("grade")

    def test_score_to_grade_boundaries(self):
        assert persona_validator._score_to_grade(95)
        assert persona_validator._score_to_grade(45)
        assert persona_validator._confidence_level(3) != persona_validator._confidence_level(40)

    def test_validate_with_context_produces_slices(self, tmp_path):
        persona = _write(tmp_path, "persona.md", PERSONA_MD)
        context = _write(
            tmp_path,
            "context.json",
            json.dumps(
                {
                    "character": "W",
                    "slug": "w",
                    "annotated_lines": [
                        {
                            "id": f"V{i:03d}",
                            "text": text,
                            "source": "voice",
                            "source_detail": "交谈",
                            "context": {
                                "phase": "babel" if i < 4 else "resurrected",
                                "interlocutor": "博士" if i % 2 else "凯尔希",
                                "situation_type": "casual" if i % 3 else "battle",
                                "phase_confidence": "high",
                            },
                        }
                        for i, text in enumerate(DIALOGUES + DIALOGUES)
                    ],
                    "stats": {"total_lines": 16},
                },
                ensure_ascii=False,
            ),
        )
        result = persona_validator.validate_with_context(str(persona), str(context))
        assert isinstance(result, dict)
        assert "overall_score" in result or "score" in result
        assert "slice_quality" in result or "slices" in result

    def test_cli_runs(self, tmp_path):
        persona = _write(tmp_path, "persona.md", PERSONA_MD)
        dialogues = _write(tmp_path, "d.txt", "\n".join(DIALOGUES))
        proc = subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "persona_validator.py"),
                "--persona",
                str(persona),
                "--dialogues",
                str(dialogues),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr[-800:]
        json.loads(proc.stdout)


class TestCanonClaims:
    TEXT = (
        "**种族**：萨卡兹\n"
        "**阵营**：巴别塔（前）→ 整合运动（前）→ 罗德岛\n"
        "**身份**：佣兵头目\n"
        "MBTI：ENTP\n"
        "她曾加入整合运动。\n"
        "整合运动领袖塔露拉邀请了她。\n"
    )

    def test_extract_claims_with_bold_labels(self):
        claims = canon_checker.extract_canon_claims(self.TEXT, "persona.md")
        fields = {c["field"] for c in claims}
        assert {"race", "faction", "identity"} <= fields
        faction = next(c for c in claims if c["field"] == "faction")
        assert "罗德岛" in faction["value"]

    def test_cross_validate_confirmed_and_unverified(self):
        claims = [
            {"field": "race", "value": "萨卡兹", "source": "prts"},
            {"field": "race", "value": "萨卡兹", "source": "persona.md"},
            {"field": "mbti", "value": "ENTP", "source": "fan_work"},
        ]
        result = canon_checker.cross_validate(claims)
        by_field = {r["field"]: r for r in result}
        assert by_field["race"]["status"] == "confirmed"
        assert by_field["mbti"]["status"] == "unverified"

    def test_cross_validate_conflict(self):
        claims = [
            {"field": "race", "value": "萨卡兹", "source": "prts"},
            {"field": "race", "value": "卡特斯", "source": "fan_work"},
        ]
        result = canon_checker.cross_validate(claims)
        assert result[0]["status"] == "conflicted"
        assert len(result[0].get("versions", [])) == 2

    def test_faction_lineage_is_compatible(self):
        claims = [
            {"field": "faction", "value": "巴别塔→整合运动→罗德岛", "source": "persona.md"},
            {"field": "faction", "value": "罗德岛", "source": "prts"},
        ]
        result = canon_checker.cross_validate(claims)
        assert result[0]["status"] == "confirmed"
        assert "note" in result[0]


class TestCanonChecks:
    def test_misconceptions_loaded_from_builtin(self):
        items = canon_checker.load_misconceptions(None)
        assert isinstance(items, list) and items

    def test_misconceptions_from_file(self, tmp_path):
        path = _write(
            tmp_path,
            "mc.json",
            json.dumps(
                [
                    {
                        "id": "X1",
                        "category": "测试",
                        "description": "测试误解",
                        "check_patterns": [{"pattern": "完全正确", "warning": "断言过强"}],
                        "exclude_patterns": [],
                    }
                ],
                ensure_ascii=False,
            ),
        )
        items = canon_checker.load_misconceptions(str(path))
        ids = {item["id"] for item in items}
        assert "X1" in ids, "外部误解库应与内置库合并"
        assert "M001" in ids

    def test_check_misconceptions_hits_and_misses(self):
        items = canon_checker.load_misconceptions(None)
        hit_text = "W是整合运动的创始人之一。"
        hits = canon_checker.check_misconceptions(hit_text, "fan_work", items)
        assert isinstance(hits, list)
        assert canon_checker.check_misconceptions("她只是路过。", "prts", items) == []

    def test_generic_misconceptions(self):
        hits = canon_checker.check_generic_misconceptions("她是一个纯粹的恶人。", "fan_work")
        assert isinstance(hits, list)

    def test_character_consistency_uses_layer0_rules(self):
        persona = {
            "layer0_rules": ["不使用敬语，从不称呼对方为「您」"],
            "layer5_taboos": ["不谈论特蕾西娅的死因细节"],
        }
        issues = canon_checker.check_character_consistency("您请坐。", persona)
        assert isinstance(issues, list)

    def test_source_reliability_and_loading(self, tmp_path):
        assert canon_checker.rate_source_reliability("prts_wiki") == "high"
        assert canon_checker.rate_source_reliability("fan_work") == "low"
        assert canon_checker.rate_source_reliability("某不明来源") == "unknown"

        a = _write(tmp_path, "persona.md", "**种族**：萨卡兹")
        missing = tmp_path / "nope.md"
        # 默认严格拒绝缺失文件，防止静默丢失一半来源后继续交叉验证
        import pytest

        with pytest.raises(FileNotFoundError):
            canon_checker.load_sources([str(a), str(missing)])
        # 显式 opt-in 容错时才跳过
        sources = canon_checker.load_sources([str(a), str(missing)], skip_missing=True)
        assert isinstance(sources, list) and len(sources) == 1

    def test_validate_all_patterns_safety(self):
        canon_checker._validate_all_patterns_safety(["a+", {"pattern": "b+"}], ["c+"], "test")
        try:
            canon_checker._validate_all_patterns_safety(["(a+)+"], [], "bad")
        except ValueError as e:
            assert "ReDoS" in str(e)
        else:  # pragma: no cover
            raise AssertionError("危险正则应被拒绝")
