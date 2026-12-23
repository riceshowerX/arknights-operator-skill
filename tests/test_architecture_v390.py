#!/usr/bin/env python3
"""v3.9.0 架构升级回归测试（离线、纯标准库断言逻辑，有/无 PyYAML / pypinyin / jsonschema 均可运行）。

覆盖本次架构收敛的核心契约：
  1. agent_brief.py：分层原声抽样（去 archive/过短/semantic、缺 id 不串号、顺序确定、同句跨桶上限）、
     校验反馈简报生成、量化段异常降级、CLI --no-write/--stdout/参数错误；
  2. skill_writer.py：入戏版 SKILL.md、persona.md 核心底线自动同步、标记外手写内容保留、幂等与 force；
  3. persona_validator.parse_persona：中文别名/三级标题/子标题保留/同级附录截断/散文 Layer 1/
     多分隔符高频词/未替换占位符过滤，以及仓库自带 persona 样例全层可解析；
  4. pipeline.py：--status 只读状态机、--json 结构化输出、awaiting_draft 非严格退出码 0 与 --strict 退出码 1、
     --resume 补齐正文后 delivery_status 变 ready 且收尾刷新 SKILL.md（即便 write 被跳过）、
     本地无 name_zh 数据自动回填、参数缺失退出码 2；
  5. Prompt 与根 SKILL.md 契约：无特蕾西娅硬编码污染、模板围栏完整闭合、伪命令与错误临时路径根除、
     文档引用的 tools/*.py 脚本均真实存在、三份 SKILL.md frontmatter 满足官方白名单规范。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT_DIR / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import agent_brief  # noqa: E402
import persona_validator  # noqa: E402
import skill_writer  # noqa: E402
from constants import ACT_TYPE_LABELS  # noqa: E402


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["ARKNIGHTS_OFFLINE"] = "1"
    return env


def _run_py(script_name: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / script_name), *args],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_subprocess_env(),
        timeout=120,
    )


def _read_frontmatter(md_text: str) -> tuple[dict[str, str], str]:
    """不依赖 PyYAML 的轻量 frontmatter 提取（本项目 frontmatter 均为简单 key: value）。"""
    assert md_text.startswith("---\n"), "缺少 YAML frontmatter"
    fm_text = md_text.split("---\n", 2)[1]
    kv: dict[str, str] = {}
    for ln in fm_text.splitlines():
        if ln.startswith((" ", "\t", "#")) or ":" not in ln:
            continue
        key, val = ln.split(":", 1)
        kv[key.strip()] = val.strip()
    return kv, fm_text


# ──────────────────────────────────────────────
# 1. agent_brief 抽样与简报编译
# ──────────────────────────────────────────────


class TestAgentBrief:
    def test_voice_samples_filter_rules_and_semantic_excluded(self) -> None:
        lines = [
            {"id": "A1", "source": "archive", "text": "该干员出身卡兹戴尔，长期参与雇佣兵作战，档案描述很长。"},
            {"id": "T1", "source": "voice", "text": "嗯。"},
            {"id": "L1", "source": "story", "text": "很长。" * 60},
            {
                "id": "V1",
                "source": "voice",
                "text": "哼，这种小事也要我来操心吗？真是麻烦透顶了。",
                "context": {
                    "interlocutor": "博士",
                    "situation_type": "casual",
                    "phase": "rhodes",
                    "phase_confidence": "high",
                },
                "speech_acts": [{"type": "question", "confidence": 0.9}],
            },
            {
                "id": "V2",
                "source": "voice",
                "text": "别这么看着我，我只是顺路过来拿点东西罢了。",
                "context": {"interlocutor": "博士", "situation_type": "combat", "phase": "rhodes"},
                "speech_acts": [{"type": "threat", "source": "semantic", "confidence": 0.4}],
            },
        ]
        samples = agent_brief.select_voice_samples(lines, max_per_group=4)
        all_ids = [ln["id"] for groups in samples.values() for _, picked in groups for ln in picked]
        assert "A1" not in all_ids, "archive 档案不是第一人称台词，不能进原声样本"
        assert "T1" not in all_ids and "L1" not in all_ids, "过短/超长碎片应被过滤"
        assert "V1" in all_ids
        act_titles = [title for title, _ in samples["by_speech_act"]]
        assert any("question" in t for t in act_titles)
        assert not any("threat" in t for t in act_titles), "semantic 低置信标签不应生成行为样本桶"

    def test_voice_samples_missing_ids_are_not_conflated_and_deterministic(self) -> None:
        # 全部不带 id 字段：早期实现若以空 id 做去重键，会把它们当成同一行导致只抽 1 句
        lines = [
            {"source": "voice", "text": f"这是第 {i} 句完全不相同的测试台词，长度足够用于抽样。"} for i in range(8)
        ]
        s1 = agent_brief.select_voice_samples(lines, max_per_group=5)
        s2 = agent_brief.select_voice_samples(lines, max_per_group=5)
        assert s1 == s2, "相同输入抽样结果必须确定一致"
        picked_count = sum(len(picked) for _, picked in s1["by_speech_act"] + s1["by_situation"])
        # 无 interlocutor / situation / speech_act 时桶为空不强制，补上 interlocutor 再测抽取数
        assert picked_count == 0
        for ln in lines:
            ln["context"] = {"interlocutor": "博士"}
            ln["speech_acts"] = [{"type": "question", "confidence": 0.8}]
        s3 = agent_brief.select_voice_samples(lines, max_per_group=4)
        inter_groups = dict(s3["by_interlocutor"])
        who = next(iter(inter_groups))
        assert len(inter_groups[who]) == 4, "无 id 的不同台词应各自独立计数并抽满上限"
        # 跨桶同一台词最多出现 2 次
        from collections import Counter

        counts = Counter(ln["text"] for groups in s3.values() for _, picked in groups for ln in picked)
        assert max(counts.values()) <= 2

    def test_build_agent_brief_full_sections_and_missing_context_degrade(self, tmp_path: Path) -> None:
        op = tmp_path / "demo"
        op.mkdir()
        (op / "operator_data.json").write_text(
            json.dumps(
                {
                    "name_zh": "测试干员",
                    "name_en": "Demo",
                    "race": "卡特斯",
                    "faction": "罗德岛",
                    "profession": "术师",
                    "tags": ["输出", "群攻"],
                    "birthday": None,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # 尚无 context.json 时的降级生成
        res_early = agent_brief.build_agent_brief("demo", output_dir=op, write=False)
        assert res_early["ok"] is True and res_early["has_context"] is False
        assert "尚未就绪" in res_early["text"]
        assert not (op / "agent_brief.md").exists()

        (op / "context.json").write_text(
            json.dumps(
                {
                    "character": "测试干员",
                    "slug": "demo",
                    "timeline": [{"id": "early", "label": "早期", "range": "1090", "summary": "在卡兹戴尔生活"}],
                    "annotated_lines": [
                        {
                            "id": f"V{i}",
                            "source": "voice",
                            "source_detail": "问候",
                            "text": f"博士，今天的任务安排好了吗？我可不想浪费时间 ({i})。",
                            "context": {"interlocutor": "博士", "phase": "rhodes", "phase_confidence": "high"},
                        }
                        for i in range(6)
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        # 提供校验报告触发第 2 节修订建议与冲突展示
        (op / "persona_validation.json").write_text(
            json.dumps(
                {
                    "overall_score": 52.5,
                    "grade": "D — 偏差较大",
                    "global": {
                        "layer0_core_personality": {
                            "score": 40.0,
                            "violations": [{"rule": "从不说脏话", "examples": [{"dialogue": "该死，又搞砸了"}]}],
                        }
                    },
                    "recommendations": [{"priority": "high", "target": "Layer 0", "suggestion": "为规则添加时期限制"}],
                    "slice_inconsistencies": [{"description": "规则在早期违反但后期未违反"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (op / "validation.json").write_text(
            json.dumps(
                {
                    "summary": {"conflicted": 1},
                    "claims": [{"status": "conflicted", "claim": "种族写作菲林（与他源冲突）"}],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        res = agent_brief.build_agent_brief("demo", output_dir=op)
        assert res["ok"] and Path(res["path"]).is_file()
        text = Path(res["path"]).read_text(encoding="utf-8")
        for section in (
            "## 0. 写作硬契约",
            "## 1. 角色基础资料卡",
            "## 2. 本轮优先修订清单",
            "## 3. 量化约束数据",
            "## 4. 原声台词证据库",
            "## 5. 时期时间线骨架",
            "## 6. 写完后的自检闭环",
        ):
            assert section in text
        assert "卡特斯" in text and "术师" in text
        assert "Layer 0 核心性格 40.0 分" in text
        assert "为规则添加时期限制" in text and "规则在早期违反但后期未违反" in text
        assert "存在 1 处多来源冲突" in text

    def test_brief_missing_dir_invalid_slug_and_formatter_exception(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bad = agent_brief.build_agent_brief("nonexistent", output_dir=tmp_path / "no-such-dir")
        assert bad["ok"] is False and "不存在" in bad["error"]
        with pytest.raises(ValueError):
            agent_brief.build_agent_brief("../escape", base_dir=str(tmp_path))

        op = tmp_path / "fmt"
        op.mkdir()
        (op / "context.json").write_text(json.dumps({"annotated_lines": []}), encoding="utf-8")
        (op / "fingerprint.json").write_text(json.dumps({"avg": 1}), encoding="utf-8")

        def _boom(_data):
            raise RuntimeError("formatter exploded")

        monkeypatch.setattr(agent_brief.data_injector, "format_fingerprint", _boom)
        text = agent_brief.format_brief_markdown(op)
        assert "formatter exploded" in text or "格式化跳过" in text

    def test_brief_cli_modes_and_usage_error(self, tmp_path: Path) -> None:
        op = tmp_path / "cli-brief"
        op.mkdir()
        (op / "context.json").write_text(
            json.dumps({"character": "命令行测试", "annotated_lines": []}), encoding="utf-8"
        )
        p_ok = _run_py(
            "agent_brief.py",
            ["--slug", "cli-brief", "--base-dir", str(tmp_path), "--no-write"],
        )
        assert p_ok.returncode == 0, p_ok.stderr
        assert p_ok.stdout.startswith("# 命令行测试")
        assert not (op / "agent_brief.md").exists(), "--no-write 不应在角色目录落盘"

        p_write = _run_py("agent_brief.py", ["--slug", "cli-brief", "--base-dir", str(tmp_path)])
        assert p_write.returncode == 0 and (op / "agent_brief.md").is_file()

        p_bad = _run_py("agent_brief.py", ["--slug", "cli-brief", "--base-dir", str(tmp_path), "--max-per-group", "0"])
        assert p_bad.returncode == 2, "非法数值参数应走统一用法错误退出码 2"


# ──────────────────────────────────────────────
# 2. skill_writer 入戏模板与增量同步
# ──────────────────────────────────────────────


class TestSkillWriterV390:
    def test_render_skill_md_onboarding_and_frontmatter_contract(self) -> None:
        md = skill_writer._render_skill_md("w", "W", description_hint="佣兵、爆破")
        kv, _ = _read_frontmatter(md)
        assert set(kv.keys()) == {"name", "description"}
        name_val = json.loads(kv["name"])
        desc_val = json.loads(kv["description"])
        assert name_val == "w"
        assert "W" in desc_val and "佣兵、爆破" in desc_val
        assert "<" not in desc_val and ">" not in desc_val and len(desc_val) <= 1024
        assert "你是 **W**" in md
        assert "## 资料加载顺序" in md and "冲突裁决与优先级" in md
        assert "## 对话红线（防出戏）" in md
        assert skill_writer.SKILL_BODY_BEGIN in md and skill_writer.SKILL_BODY_END in md

    def test_refresh_syncs_persona_digest_preserves_outside_and_idempotent(self, tmp_path: Path) -> None:
        out = tmp_path / "w"
        out.mkdir()
        (out / "meta.json").write_text(
            json.dumps({"name": "W", "slug": "w", "impression": "戏谑的佣兵", "tags": {"personality": ["狡黠"]}}),
            encoding="utf-8",
        )
        r_init = skill_writer.refresh_skill_md_from_artifacts(out, "w", "W")
        assert r_init["skill_md"] == "created"

        # 模拟用户在 END 标记后手写补充段落
        sk_path = out / "SKILL.md"
        custom_note = "\n## 我的专属补充\n这段手写内容不能被工具覆盖。\n"
        sk_path.write_text(sk_path.read_text(encoding="utf-8") + custom_note, encoding="utf-8")

        (out / "persona.md").write_text(
            "## Layer 0：核心性格\n- 绝不主动向敌人低头\n\n## Layer 5：禁忌\n- 不拿家人开玩笑\n",
            encoding="utf-8",
        )
        r1 = skill_writer.refresh_skill_md_from_artifacts(out, "w", "W")
        assert r1["changed"] is True
        text1 = sk_path.read_text(encoding="utf-8")
        assert "绝不主动向敌人低头" in text1 and "不拿家人开玩笑" in text1
        assert "我的专属补充" in text1 and "这段手写内容不能被工具覆盖。" in text1

        # 幂等：输入不变再次刷新不应产生写入变更
        r2 = skill_writer.refresh_skill_md_from_artifacts(out, "w", "W")
        assert r2["changed"] is False and sk_path.read_text(encoding="utf-8") == text1

        # 修改 persona 后自动同步新底线，旧速览被替换
        (out / "persona.md").write_text("## Layer 0：核心性格\n- 永远先保护同伴撤离\n", encoding="utf-8")
        skill_writer.refresh_skill_md_from_artifacts(out, "w", "W")
        text2 = sk_path.read_text(encoding="utf-8")
        assert "永远先保护同伴撤离" in text2 and "绝不主动向敌人低头" not in text2
        assert "我的专属补充" in text2

    def test_refresh_respects_user_custom_skill_without_markers(self, tmp_path: Path) -> None:
        out = tmp_path / "custom"
        out.mkdir()
        custom = '---\nname: custom\ndescription: "自定义"\n---\n\n# 完全手写的角色入口\n'
        (out / "SKILL.md").write_text(custom, encoding="utf-8")
        res = skill_writer.refresh_skill_md_from_artifacts(out, "custom", "自定义")
        assert res["skill_md"] == "kept_user_custom" and res["changed"] is False
        assert (out / "SKILL.md").read_text(encoding="utf-8") == custom

    def test_bundled_skill_frontmatters_pass_official_rules(self) -> None:
        for rel in (".", "operators/w", "operators/te-lei-xi-ya"):
            text = (ROOT_DIR / rel / "SKILL.md").read_text(encoding="utf-8")
            kv, _ = _read_frontmatter(text)
            allowed = {"name", "description", "license", "allowed-tools", "metadata"}
            assert set(kv.keys()) <= allowed, f"{rel} frontmatter 含非白名单顶层键"
            name = json.loads(kv["name"]) if kv["name"].startswith('"') else kv["name"]
            desc = json.loads(kv["description"]) if kv["description"].startswith('"') else kv["description"]
            assert re.fullmatch(r"[a-z0-9-]+", name), f"{rel} name 不符合 hyphen-case"
            assert "<" not in desc and ">" not in desc and len(desc) <= 1024


# ──────────────────────────────────────────────
# 3. persona_validator.parse_persona 容错解析
# ──────────────────────────────────────────────


class TestParsePersonaRobustness:
    def _parse_text(self, tmp_path: Path, text: str) -> dict:
        p = tmp_path / "p.md"
        p.write_text(text, encoding="utf-8")
        return persona_validator.parse_persona(str(p))

    def test_chinese_alias_headings_and_subsections_and_appendix_stop(self, tmp_path: Path) -> None:
        res = self._parse_text(
            tmp_path,
            """# 角色 — Persona

## 核心性格与底线

1. 绝不轻易许诺
- 不说「您」
### 特殊情境补充
- 面对强敌时先观察再出手

## 表达风格

### 口头禅与高频词
口头禅：「嗯哼」
高频词：佣兵， 麻烦、「炸弹」 price

## 禁忌与边界
- 不提过去

## 附录：额外资料
- 附录内容绝不能混进禁忌
""",
        )
        assert res["layer0_rules"] == ["绝不轻易许诺", "不说「您」", "面对强敌时先观察再出手"]
        assert res["layer2_style"]["frequent_words"] == ["佣兵", "麻烦", "炸弹", "price"]
        assert res["layer2_style"]["catchphrases"] == "「嗯哼」"
        assert res["layer5_taboos"] == ["不提过去"]

    def test_h3_layer_headings_and_prose_layer1_and_placeholder_filter(self, tmp_path: Path) -> None:
        res = self._parse_text(
            tmp_path,
            """# 角色

### Layer 0 核心性格
- 不欺骗同伴
### Layer 1：身份
我是来自卡兹戴尔的佣兵，不需要别人替我安排命运。我也不会向任何人摇尾乞怜。
## Layer 2 表达风格
### 说话风格补充
她的常用说法是「没事吧」和「让开」，很有辨识度。
- 口头禅：{列表，直接用引号括起来}
- 高频词：{词1}、{词2}
""",
        )
        assert res["layer0_rules"] == ["不欺骗同伴"]
        assert len(res["layer1_identity"]) == 2
        assert "catchphrases" in res["layer2_style"] and "{" not in res["layer2_style"]["catchphrases"]
        assert "frequent_words" not in res["layer2_style"]

    def test_bundled_sample_personas_parse_cleanly(self) -> None:
        for slug in ("w", "te-lei-xi-ya"):
            p = ROOT_DIR / "operators" / slug / "persona.md"
            parsed = persona_validator.parse_persona(str(p))
            for key in ("layer0_rules", "layer1_identity", "layer3_values", "layer4_relations", "layer5_taboos"):
                assert parsed[key], f"{slug} 的 {key} 不应为空"
            assert parsed["layer2_style"].get("frequent_words")


# ──────────────────────────────────────────────
# 4. pipeline 离线端到端、状态机与退出码契约
# ──────────────────────────────────────────────

_OFFLINE_VOICE_LINES = [
    ("任命助理", "别站那么远，靠近点说。今天还有什么麻烦事要处理？"),
    ("交谈1", "哼，这点小事也值得大惊小怪？交给我就行了。"),
    ("交谈2", "报酬先说好，我不做亏本买卖……不过你的忙，另算。"),
    ("晋升后交谈1", "想让我拼命？可以啊，拿出能让我信服的筹码来。"),
    ("信赖提升后交谈1", "别以为给你几次好脸色就是跟你交心了，还早得很呢。"),
    ("闲置", "睡着了？真是的……起码披件外套吧，着凉了我可不管。"),
    ("干员报到", "新面孔？行吧，规矩我都懂，别指望我说什么漂亮话。"),
    ("观看作战记录", "这招有点意思，下次我也试试看。"),
    ("精英化晋升1", "算你有点眼光。放心，拿了你这份钱，事肯定给你办利索。"),
    ("任命队长", "都听好了，跟紧我，谁掉队了我可不回头救……骗你的，抓紧点！"),
    ("行动开始", "速战速决，别拖拖拉拉的！"),
    ("作战中1", "给我让开！"),
    ("完成高难行动", "看到没？这才叫专业。回去记得给我记一功。"),
    ("3星结束行动", "干净利落，收工！"),
    ("问候", "哟，今天来得挺早啊。"),
    ("新年祝福", "新年？又老一岁而已……给，红包，别多想，顺手包的。"),
]

_GOOD_PERSONA = """# 莫比测试员 — Persona

## Layer 0：核心性格
- 从不说「您」或敬语，称呼对方直接用「你」
- 面对夸奖或感谢时不会坦诚接受，而是用「顺手」「别多想」之类的话掩饰关心
- 做出承诺时不使用空洞保证，强调把事情办利索

## Layer 1：身份
- 我是莫比测试员，佩洛族干员
- 我不靠别人的夸奖活着，报酬和实力才是硬道理

## Layer 2：表达风格
- 自称：用「我」，偶尔省略主语
- 口头禅：「哼」、「真是的」、「别多想」
- 高频词：麻烦、报酬、给我、别

### 说话方式
句子偏短，带一点戏谑和嘴硬，关心人的话会藏在抱怨后面。

### 你会怎么说
> 有人道谢：哼，谢什么，别忘了报酬就行。

## Layer 3：决策与判断
- 同伴遇险时不会为了报酬见死不救，账可以之后再算

## Layer 4：关系行为
- 对博士：嘴上嫌弃麻烦，行动上从不含糊

## Layer 5：边界与雷区
- 不主动拿自己的过去开玩笑

## Correction 记录
（暂无）
"""

_GOOD_KNOWLEDGE = """# 莫比测试员 — Knowledge

## 角色概览
莫比测试员是佩洛族，任职于罗德岛的特种干员（处决者分支），出身卡兹戴尔。

## 阵营与归属
- 当前与罗德岛合作，承担外勤任务。

## 关键人物关系
- **博士**：协作对象，嘴上计较报酬，实际对博士的安全上心。
"""


def _make_local_operator_dir(tmp_path: Path, include_name_zh: bool = True) -> Path:
    op = tmp_path / "mobi-test"
    op.mkdir(parents=True, exist_ok=True)
    payload = {
        "slug": "mobi-test",
        "name_en": "Mobi",
        "race": "佩洛",
        "faction": "罗德岛",
        "profession": "特种",
        "branch": "处决者",
        "voice_lines": [{"title": t, "text": x} for t, x in _OFFLINE_VOICE_LINES],
    }
    if include_name_zh:
        payload["name_zh"] = "莫比测试员"
    (op / "operator_data.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return op


class TestPipelineStateMachineOffline:
    def test_offline_full_two_stage_human_agent_loop(self, tmp_path: Path) -> None:
        op = _make_local_operator_dir(tmp_path)

        # 阶段 1：非严格模式 awaiting_draft 退出码为 0（正常交接，不是故障）
        p1 = _run_py(
            "pipeline.py",
            [
                "--name",
                "莫比测试员",
                "--slug",
                "mobi-test",
                "--output-dir",
                str(op),
                "--skip-fetch",
                "--mode",
                "function",
                "--json",
            ],
        )
        assert p1.returncode == 0, f"awaiting_draft 非严格模式应退出码 0:\n{p1.stderr[-1500:]}"
        report1 = json.loads(p1.stdout.strip().splitlines()[-1])
        assert report1["status"] == "awaiting_draft"
        assert report1["overall_status"] == "awaiting_draft"
        assert report1["missing_deliverables"] == ["knowledge.md", "persona.md"]
        assert report1["next_action"]["action"] == "compose_draft"

        # 自动产出简报与入戏版 SKILL.md，meta 标记 pending_ai_draft
        brief_path = op / "agent_brief.md"
        assert brief_path.is_file() and "原声台词证据库" in brief_path.read_text(encoding="utf-8")
        sk1 = (op / "SKILL.md").read_text(encoding="utf-8")
        assert sk1.startswith("---\n") and "你是 **莫比测试员**" in sk1
        meta1 = json.loads((op / "meta.json").read_text(encoding="utf-8"))
        assert meta1["delivery_status"] == "pending_ai_draft"

        # --status 只读查询：不带 --name 只用 --output-dir 也能查，且不写任何文件
        sk_before = (op / "SKILL.md").read_bytes()
        ps = _run_py("pipeline.py", ["--output-dir", str(op), "--status"])
        assert ps.returncode == 0, ps.stderr
        st = json.loads(ps.stdout)
        assert st["status"] == "awaiting_draft" and st["next_action"]["action"] == "compose_draft"
        assert (op / "SKILL.md").read_bytes() == sk_before

        # --strict 下缺正文必须失败（退出码 1）
        p_strict_early = _run_py(
            "pipeline.py",
            ["--name", "莫比测试员", "--output-dir", str(op), "--skip-fetch", "--resume", "--strict", "--json"],
        )
        assert p_strict_early.returncode == 1
        report_strict = json.loads(p_strict_early.stdout.strip().splitlines()[-1])
        assert report_strict["exit_code"] == 1

        # 阶段 2：模拟 AI 写入正文后 --resume --strict 闭环交付
        (op / "knowledge.md").write_text(_GOOD_KNOWLEDGE, encoding="utf-8")
        (op / "persona.md").write_text(_GOOD_PERSONA, encoding="utf-8")
        p2 = _run_py(
            "pipeline.py",
            [
                "--name",
                "莫比测试员",
                "--output-dir",
                str(op),
                "--skip-fetch",
                "--resume",
                "--strict",
                "--mode",
                "function",
                "--json",
            ],
        )
        assert p2.returncode == 0, f"严格闭环应通过:\n{p2.stderr[-2000:]}"
        report2 = json.loads(p2.stdout.strip().splitlines()[-1])
        assert report2["status"] == "completed" and report2["overall_status"] == "ready"
        assert report2["next_action"]["action"] == "done"
        assert report2["validation"]["persona_score"] >= 60.0

        # meta 从 pending 翻转为 ready，SKILL.md 速览在 write 被跳过时仍由收尾刷新
        meta2 = json.loads((op / "meta.json").read_text(encoding="utf-8"))
        assert meta2["delivery_status"] == "ready" and "missing_deliverables" not in meta2
        sk2 = (op / "SKILL.md").read_text(encoding="utf-8")
        assert "掩饰关心" in sk2, "收尾刷新必须把 persona.md 的新 Layer 0 同步到 SKILL.md"

    def test_status_not_found_and_missing_name_usage_error(self, tmp_path: Path) -> None:
        ps = _run_py("pipeline.py", ["--output-dir", str(tmp_path / "does-not-exist"), "--status"])
        assert ps.returncode == 1
        data = json.loads(ps.stdout)
        assert data["status"] == "not_found"

        # 非 status 模式缺 --name → 统一参数错误退出码 2
        p_no_name = _run_py("pipeline.py", ["--output-dir", str(tmp_path)])
        assert p_no_name.returncode == 2

    def test_skip_fetch_local_data_without_name_zh_backfills_character(self, tmp_path: Path) -> None:
        op = _make_local_operator_dir(tmp_path, include_name_zh=False)
        proc = _run_py(
            "pipeline.py",
            [
                "--name",
                "回填测试员",
                "--slug",
                "mobi-test",
                "--output-dir",
                str(op),
                "--skip-fetch",
                "--mode",
                "function",
                "--step",
                "annotate",
            ],
        )
        assert proc.returncode == 0, proc.stderr[-1500:]
        ctx = json.loads((op / "context.json").read_text(encoding="utf-8"))
        assert ctx["character"] == "回填测试员"

    def test_allow_incomplete_explicit_opt_in_returns_success(self, tmp_path: Path) -> None:
        op = _make_local_operator_dir(tmp_path)
        proc = _run_py(
            "pipeline.py",
            [
                "--name",
                "莫比测试员",
                "--output-dir",
                str(op),
                "--skip-fetch",
                "--allow-incomplete",
                "--mode",
                "function",
                "--json",
            ],
        )
        assert proc.returncode == 0
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        assert report["status"] == "skeleton_only" and report["success"] is True
        meta = json.loads((op / "meta.json").read_text(encoding="utf-8"))
        assert meta["delivery_status"] == "skeleton_only"


# ──────────────────────────────────────────────
# 5. Prompt / 根 SKILL.md 去串味与防腐契约
# ──────────────────────────────────────────────


class TestPromptAndSkillContracts:
    def test_persona_builder_has_single_closed_fence_with_all_layers(self) -> None:
        text = (TOOLS_DIR / "_prompts" / "persona_builder.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```markdown\n(.*?)\n```", text, flags=re.DOTALL)
        assert len(blocks) == 1, "persona_builder.md 应只包含一个完整闭合的权威模板代码块"
        body = blocks[0]
        for i in range(6):
            assert f"## Layer {i}" in body
        assert "## Correction 记录" in body
        assert "- 口头禅：" in body and "- 高频词：" in body and "- 自称：" in body
        # 确认解析器能完整解析这个权威模板（即便部分占位未填也不串层）
        tmp = Path(os.environ.get("TMPDIR", "/tmp")) / "pb_check.md"
        _ = tmp

    def test_authoritative_template_is_parseable_by_our_parser(self, tmp_path: Path) -> None:
        text = (TOOLS_DIR / "_prompts" / "persona_builder.md").read_text(encoding="utf-8")
        body = re.findall(r"```markdown\n(.*?)\n```", text, flags=re.DOTALL)[0]
        p = tmp_path / "from_template.md"
        p.write_text(body, encoding="utf-8")
        parsed = persona_validator.parse_persona(str(p))
        assert len(parsed) == 7  # 7 个契约键齐全，不抛异常

    def test_no_theresa_hardcoded_presets_or_fake_commands_left(self) -> None:
        kb = (TOOLS_DIR / "_prompts" / "knowledge_builder.md").read_text(encoding="utf-8")
        ka = (TOOLS_DIR / "_prompts" / "knowledge_analyzer.md").read_text(encoding="utf-8")
        pb = (TOOLS_DIR / "_prompts" / "persona_builder.md").read_text(encoding="utf-8")
        ch = (TOOLS_DIR / "_prompts" / "correction_handler.md").read_text(encoding="utf-8")
        root_skill = (ROOT_DIR / "SKILL.md").read_text(encoding="utf-8")

        assert "特蕾西娅专属" not in kb
        assert "特蕾西娅专属" not in ka
        assert "特蕾西娅专属示例" not in pb
        assert "特蕾西娅的" not in ch
        assert "{DATA_CONTEXT}" not in kb and "{DATA_CONTEXT}" not in pb
        assert "console 占" not in pb

        # 根 SKILL.md 不再包含旧版腐烂路径、漏 --output 手工管线、特蕾西娅预设全文和伪斜杠命令表
        assert "operator_data_out.txt" not in root_skill
        assert "## 特蕾西娅角色预设" not in root_skill
        assert "`/list-operators` |" not in root_skill
        assert "agent_brief.md" in root_skill and "--status" in root_skill and "--json" in root_skill
        assert (ROOT_DIR / "docs" / "presets" / "theresa.md").is_file()

    def test_every_tool_script_referenced_in_root_skill_exists(self) -> None:
        root_skill = (ROOT_DIR / "SKILL.md").read_text(encoding="utf-8")
        referenced = set(re.findall(r"tools/([A-Za-z0-9_]+\.py)", root_skill))
        assert referenced, "根 SKILL.md 应引用流水线工具脚本"
        for script in referenced:
            assert (TOOLS_DIR / script).is_file(), f"根 SKILL.md 引用了不存在的脚本: tools/{script}"

    def test_canonical_labels_used_for_all_nine_act_types(self) -> None:
        # 确保 agent_brief 引用的 ACT_TYPE_LABELS 保持 9 种话语行为全集
        assert len(ACT_TYPE_LABELS) == 9


# ──────────────────────────────────────────────
# 6. 同进程分支覆盖（pipeline 状态机 / main / 隐式 slug 对齐）
# ──────────────────────────────────────────────


class TestPipelineInProcessBranches:
    def test_collect_pipeline_status_lifecycle_states(self, tmp_path: Path) -> None:
        import pipeline

        out = tmp_path / "lifecycle"
        missing = pipeline.collect_pipeline_status(out)
        assert missing["status"] == "not_found" and missing["next_action"]["action"] == "run_pipeline"

        out.mkdir()
        # 显式传入 --slug 与目录名不一致时不会被误判
        in_prog = pipeline.collect_pipeline_status(out, slug="lifecycle", name="测试")
        assert in_prog["status"] == "in_progress"
        assert in_prog["next_action"]["action"] == "run_pipeline"

        (out / "meta.json").write_text(json.dumps({"slug": "lifecycle", "name": "测试"}), encoding="utf-8")
        (out / "operator_data.json").write_text(
            json.dumps({"slug": "lifecycle", "name_zh": "测试", "voice_lines": [{"text": "你好"}]}), encoding="utf-8"
        )
        (out / "context.json").write_text(
            json.dumps({"slug": "lifecycle", "character": "测试", "annotated_lines": [{"text": "你好，我是测试。"}]}),
            encoding="utf-8",
        )
        early_ctx = pipeline.collect_pipeline_status(out, slug="lifecycle")
        assert early_ctx["status"] == "in_progress" and early_ctx["steps"]["annotate"] is True

        for fname in ("fingerprint.json", "speech_act_profile.json", "temporal_slices.json", "relationship_graph.json"):
            (out / fname).write_text('{"ok": 1}', encoding="utf-8")

        await_draft = pipeline.collect_pipeline_status(out, slug="lifecycle")
        assert await_draft["status"] == "awaiting_draft"
        assert await_draft["next_action"]["action"] == "compose_draft"
        assert "knowledge.md" in await_draft["missing_deliverables"]

        (out / "knowledge.md").write_text(_GOOD_KNOWLEDGE, encoding="utf-8")
        (out / "persona.md").write_text(_GOOD_PERSONA, encoding="utf-8")
        (out / "SKILL.md").write_text("# test skill\n", encoding="utf-8")
        (out / "persona_validation.json").write_text(
            json.dumps({"overall_score": 42.0, "grade": "D", "score": 42.0}), encoding="utf-8"
        )
        (out / "validation.json").write_text(json.dumps({"summary": {"conflicted": 0}}), encoding="utf-8")
        rev = pipeline.collect_pipeline_status(out, slug="lifecycle")
        assert rev["status"] == "needs_revision"
        assert rev["next_action"]["action"] == "revise_and_revalidate"
        assert rev["steps"]["validate"] is True and rev["steps"]["write"] is True

        # canon 冲突但 persona 分高也应判为 needs_revision
        (out / "persona_validation.json").write_text(
            json.dumps({"overall_score": 85.0, "grade": "B"}), encoding="utf-8"
        )
        (out / "validation.json").write_text(json.dumps({"summary": {"conflicted": 2}}), encoding="utf-8")
        rev2 = pipeline.collect_pipeline_status(out, slug="lifecycle")
        assert rev2["status"] == "needs_revision" and rev2["validation"]["canon_conflicted"] == 2

        # 修正后进入 ready；run_full 的 --allow-incomplete 在 resume 且缺正文时由 meta.delivery_status 表达
        (out / "validation.json").write_text(json.dumps({"summary": {"conflicted": 0}}), encoding="utf-8")
        (out / "meta.json").write_text(
            json.dumps({"slug": "lifecycle", "name": "测试", "delivery_status": "ready"}), encoding="utf-8"
        )
        done = pipeline.collect_pipeline_status(out, slug="lifecycle")
        assert done["status"] == "ready" and done["next_action"]["action"] == "done"
        assert done["completed_steps"] == ["fetch", "annotate", "analyze", "validate", "write"]

    def test_main_in_process_flags_and_exit_codes(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import pipeline

        # 1. --status 无参数（既无 --name 也无 --slug / --output-dir）→ 用法错误 SystemExit(2)
        monkeypatch.setattr(sys, "argv", ["pipeline.py", "--status"])
        with pytest.raises(SystemExit) as e0:
            pipeline.main()
        assert e0.value.code == 2

        # 2. --status 对不存在目录 → 打印 JSON 并 SystemExit(1)
        missing_dir = tmp_path / "absent"
        monkeypatch.setattr(sys, "argv", ["pipeline.py", "--status", "--output-dir", str(missing_dir)])
        with pytest.raises(SystemExit) as e1:
            pipeline.main()
        assert e1.value.code == 1
        assert json.loads(capsys.readouterr().out.strip())["status"] == "not_found"

        # 3. --status 对正常目录 → 直接正常返回（不抛 SystemExit）
        op = _make_local_operator_dir(tmp_path)
        monkeypatch.setattr(sys, "argv", ["pipeline.py", "--status", "--name", "莫比测试员", "--output-dir", str(op)])
        pipeline.main()
        assert json.loads(capsys.readouterr().out.strip())["slug"] == "mobi-test"

        # 4. 非 status 缺 --name → SystemExit(2)
        monkeypatch.setattr(sys, "argv", ["pipeline.py", "--output-dir", str(op)])
        with pytest.raises(SystemExit) as e2:
            pipeline.main()
        assert e2.value.code == 2

        # 5. 非法 slug → PipelineConfig ValueError → SystemExit(2)
        monkeypatch.setattr(sys, "argv", ["pipeline.py", "--name", "测试", "--slug", "../bad", "--output-dir", str(op)])
        with pytest.raises(SystemExit) as e3:
            pipeline.main()
        assert e3.value.code == 2

        # 6. --allow-incomplete --json 同进程跑 full → skeleton_only 且正常返回（不抛 SystemExit）
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "pipeline.py",
                "--name",
                "莫比测试员",
                "--output-dir",
                str(op),
                "--skip-fetch",
                "--mode",
                "function",
                "--allow-incomplete",
                "--json",
            ],
        )
        pipeline.main()
        last_line = capsys.readouterr().out.strip().splitlines()[-1]
        rep = json.loads(last_line)
        assert rep["overall_status"] == "skeleton_only" and rep["status"] == "skeleton_only"
        assert rep["exit_code"] == 0 and rep["success"] is True

        # 7. 单步模式失败 + --json（在空目录跑 analyze 因缺 context.json 失败）→ status="failed", SystemExit(1)
        empty = tmp_path / "empty-step"
        empty.mkdir()
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "pipeline.py",
                "--name",
                "莫比测试员",
                "--output-dir",
                str(empty),
                "--step",
                "analyze",
                "--mode",
                "function",
                "--json",
            ],
        )
        with pytest.raises(SystemExit) as e4:
            pipeline.main()
        assert e4.value.code == 1
        rep_fail = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert rep_fail["status"] == "failed" and rep_fail["success"] is False

    def test_align_implicit_slug_boundaries(self, tmp_path: Path) -> None:
        import pipeline

        out = tmp_path / "implicit"
        out.mkdir()
        (out / "context.json").write_text(
            json.dumps({"slug": "custom-x", "character": "莫比测试员", "annotated_lines": []}), encoding="utf-8"
        )
        # 未显式传 slug + 同中文名 → 自动对齐
        r1 = pipeline.PipelineRunner(pipeline.PipelineConfig(name="莫比测试员", output_dir=str(out)))
        r1._align_implicit_slug()
        assert r1.config.slug == "custom-x"

        # 显式传了 slug → 尊重显式参数，不自动覆盖
        r2 = pipeline.PipelineRunner(pipeline.PipelineConfig(name="莫比测试员", slug="explicit-y", output_dir=str(out)))
        r2._align_implicit_slug()
        assert r2.config.slug == "explicit-y"

        # 角色中文名不同 → 绝不对齐，annotate 身份防线拦截返回 False
        r3 = pipeline.PipelineRunner(pipeline.PipelineConfig(name="另一个角色", slug="custom-x", output_dir=str(out)))
        r3.config.slug = "other-auto"
        r3._align_implicit_slug()
        assert r3.config.slug == "other-auto"
        (out / "operator_data.json").write_text(
            json.dumps({"slug": "custom-x", "name_zh": "另一个名字", "voice_lines": []}), encoding="utf-8"
        )
        assert r3.step_annotate() is False


class TestAgentBriefExtraBranches:
    def test_format_brief_handles_non_dict_context_and_empty_keys(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        op = tmp_path / "edge-brief"
        op.mkdir()
        (op / "context.json").write_text("[]", encoding="utf-8")  # JSON 合法但不是 dict
        text = agent_brief.format_brief_markdown(op, slug="edge-brief", max_per_group=2)
        assert "## 0. 写作硬契约" in text and "## 4. 原声台词证据库" in text
        from collections import Counter

        assert agent_brief._top_keys(Counter(), 3) == []
        assert agent_brief._top_keys(Counter({"b": 2, "a": 2, "c": 5}), 2) == ["c", "a"]

    def test_cli_stdout_flag_writes_file_and_prints(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "stdout-cli"
        out.mkdir()
        (out / "context.json").write_text(json.dumps({"character": "打印测试"}), encoding="utf-8")
        import cli as cli_mod

        monkeypatch.setattr(
            sys,
            "argv",
            [
                "agent_brief.py",
                "--slug",
                "stdout-cli",
                "--base-dir",
                str(tmp_path),
                "--stdout",
                "--max-per-group",
                "1",
            ],
        )
        agent_brief.main()
        printed = capsys.readouterr().out
        assert printed.startswith("# 打印测试")
        assert (out / "agent_brief.md").is_file(), "--stdout 未加 --no-write 时仍应落盘"
        assert cli_mod is not None
