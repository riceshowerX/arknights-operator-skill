**English** | **中文**

<div align="center">

<img src="docs/assets/icon.png" width="120" alt="Arknights Operator Skill">

# Arknights Operator Skill

**把 PRTS 上的公开语料，蒸馏成可运行、可验证、可回滚的角色档案**

<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-101216.svg" alt="License"></a>
<a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-2F5D8A.svg" alt="Python"></a>
<a href="tests/"><img src="https://img.shields.io/badge/tests-668%20passed-2F8A5B.svg" alt="Tests"></a>
<a href="tests/COVERAGE.md"><img src="https://img.shields.io/badge/coverage-71%25-E4572E.svg" alt="Coverage"></a>
<a href=".github/workflows/ci.yml"><img src="https://img.shields.io/badge/CI-Linux%20%2B%20Windows-4A5058.svg" alt="CI"></a>
<a href="SKILL.md"><img src="https://img.shields.io/badge/compatible-AgentSkills-6B7280.svg" alt="AgentSkills"></a>

<sub>MIT · Python 3.10+ · 运行期零第三方依赖 · 生成环节需要 AI Agent</sub>

</div>

> 「……我在。」

---

## 一分钟读懂

| 维度 | 说明 |
|---|---|
| **它是什么** | 一条命令行流水线：从 PRTS Wiki 抓公开语料 → 量化成 8 维语言指纹、关系图谱、时序切片 → 交给 AI Agent 写成 `knowledge.md` / `persona.md` → 用真实台词反测人格 |
| **它不是什么** | 不是聊天前端 · 不替角色续写剧情 · 不承诺 100% 官方口径 · 不能商用 |
| **你得到什么** | 一个 `operators/<slug>/` 目录：13 个产物文件 + 版本归档，每条结论都带**来源与置信度** |
| **要花多少钱** | 工具链本身 **0 token**（不调 LLM）；只有「让 Agent 写文本」那一步需要模型 |
| **跑起来要多久** | 装好即用；仓库自带样例，**30 秒**离线跑通全流程 |

> [!IMPORTANT]
> **「不需要 API」这句话只对一半。**
> 工具链不调用任何 LLM，也不需要 API Key——它只发 HTTP 请求抓 PRTS 页面。
> 但 `knowledge.md` 与 `persona.md` 这两层**必须由 AI Agent 生成**，那一步需要模型：用 Claude Code、Cursor 之类的客户端，或你自己的 API Key 都可以。
> 本文说的「零依赖」指 **Python 运行时依赖为零**，不是「不需要模型」。

---

## 目录

| 我想…… | 去看 |
|---|---|
| 搞清这东西到底产出什么 | [30 秒看效果](#30-秒看效果) |
| 马上跑一次 | [安装](#1-安装) → [30 秒离线试跑](#2-30-秒离线试跑不联网不抓取) |
| 蒸馏自己的角色 | [蒸馏一个新角色](#3-蒸馏一个新角色) → [接进 Agent](#4-作为-agent-skill-使用) |
| 知道数据可不可信 | [产物与可信度](#产物与可信度) · [工程质量](#工程质量) |
| 判断还原度够不够 | [还原度与局限](#还原度与局限) |
| 改代码 / 提 PR | [AGENTS.md](AGENTS.md) · [CONTRIBUTING.md](CONTRIBUTING.md) |

---

## 为什么需要它

角色扮演的常见做法各自卡在不同的地方：

| 做法 | 卡在哪里 | 这里怎么解 |
|---|---|---|
| 一段很长的 system prompt | 信息平铺，冲突时模型随机挑一个 | 五层优先级，高层**无条件覆盖**低层 |
| 手写角色卡 | 靠作者语感，改一处要通读全文 | 从真实台词量化提取，改数据不改文风 |
| 把 Wiki 全文喂进上下文 | 设定淹没风格，信号被稀释 | 先降维成 8 维指纹 + 关系图，再按需注入 |
| 微调 / LoRA | 成本高、不可解释、难回滚 | 零训练、可读、可 diff、可回滚 |

核心差别在于**把「可量化的」和「不可量化的」切开**：

| 阶段 | 做什么 | 谁来做 |
|---|---|---|
| **量化** | 抓取、清洗、语境标注、统计、交叉验证 | Python 脚本，零第三方运行时依赖 |
| **成文** | 把量化证据写成 `knowledge.md` / `persona.md` | 你正在用的 AI Agent，按 `tools/_prompts/` 的模板 |
| **校验** | 用真实台词反测人格、按来源优先级裁决设定冲突 | `persona_validator` / `canon_checker` |

脚本不做创作，所以结果可复现、可测试；Agent 不碰原始数据，所以不会编造她没说过的话。

---

## 30 秒看效果

<sub>先看产物，再决定要不要装。</sub>

人格层的开头长这样（[`operators/te-lei-xi-ya/persona.md`](operators/te-lei-xi-ya/persona.md)）：

```markdown
## Layer 0：核心性格（最高优先级，任何情况下不得违背）

- 说话如同低语，但能让整个房间安静下来倾听——不是因为威严，而是因为温柔
- 常用「我们」而非「我」，但从不说「我的子民」——她说的是「我们的同胞」
- 从不用命令的口吻，而是用邀请和请求——「你愿意和我一起吗？」「请让我来承担。」
```

一个档案目录，13 个文件加版本归档：

```text
operators/<slug>/
├── operator_data.json       # 基础资料（PRTS 抓取）        ┐
├── story_data.json          # 结构化剧情对话（含场景标注）   │ 抓取
├── context.json             # 谁、在哪、对谁说、什么时期     │ 标注
├── speech_act_profile.json  # 话语行为：她在用语言「做什么」  │
├── fingerprint.json         # 8 维语言指纹                 ├ 分析
├── relationship_graph.json  # 关系图谱报告（计数与轨迹）     │
├── temporal_slices.json     # 时序切片与语言演变            ┘
├── validation.json          # 多来源设定交叉验证             ┐ 校验
├── persona_validation.json  # 人格一致性评分                ┘
├── meta.json                # 元数据、纠错记录、版本号       ┐ 写入
├── SKILL.md                 # 可调用入口                   ┘
├── knowledge.md             # 知识层（Agent 依据证据生成）   ┐ 人工环节
├── persona.md               # 人格层（五层优先级结构）       ┘
└── versions/                # 历史版本归档，支持回滚
```

### 最关键的一个设计：`phase_scope`

`context.json` 不只存结论，也存**结论的粒度**。W 的真实统计（55 行 = 38 条语音 + 8 条剧情 + 9 段档案）：

```json
{
  "total_lines": 55,
  "phase_profile": {
    "primary_phase": "rhodes",
    "candidates": ["babel", "integration", "chernobog", "resurrected", "rhodes"],
    "confidence": "medium",
    "source": "现时描述「…与罗德岛达成合作共识，并持续至今」→ rhodes（履历: babel→integration→chernobog→resurrected→rhodes）"
  },
  "phase_distribution": { "babel": 9, "rhodes": 37 },
  "phase_scope_distribution": { "line": 9, "corpus": 37 }
}
```

`line` 与 `corpus` 的区别是这套工具链的诚实之处：

| scope | 含义 | 例子 |
|---|---|---|
| `line` | **这句台词自身**有时期证据 | V008 提到「特蕾西娅」——专有名词命中 |
| `corpus` | 只是「**这个角色整体**处在该时期」 | 其余 37 条语音没有时期线索 |
| `prior` | 仅由默认值 / 常量表分配 | 查不到任何归属时的兜底 |

两种结论混在一起时，下游的时序工具会做假对比，所以 `temporal_slicer` **只吃 `line`**：

```json
{
  "slice_count": 1,
  "scope_distribution": { "line": 9, "corpus": 37 },
  "rule_count": 0,
  "rules_skipped": { "整体": "只有 1 个时期切片，无法做时期对比" }
}
```

结果为 0 条规则是**如实报告**，不是漏算。`--interactive` 可以把 `corpus` 行逐条过一遍人工：回车保留、输入时期 id 覆盖（改后自动升为 `high` + `line`）、`q` 结束。

---

## 快速开始

<sub>安装 → 离线跑通 → 蒸馏新角色 → 接进 Agent。</sub>

### 1. 安装

```bash
git clone https://github.com/riceshowerX/arknights-operator-skill
cd arknights-operator-skill

pip install -e .            # 工具本体（运行期零第三方依赖）
pip install -e ".[dev]"     # 加 pytest / ruff / mypy，用于跑测试
```

不克隆也可以直接装打包好的 wheel（版本号与 [Releases](https://github.com/riceshowerX/arknights-operator-skill/releases) 页一致）：

```bash
V=3.8.1
pip install "https://github.com/riceshowerX/arknights-operator-skill/releases/download/v$V/arknights_operator_skill-$V-py3-none-any.whl"
```

需要 Python 3.10+。可选 `.[full]` 会装 `pypinyin`，仅用于中文名转拼音 slug 的兜底。

### 2. 30 秒离线试跑（不联网、不抓取）

仓库自带一个精简样例（`operators/w`，47 行台词摘录）：

```bash
cp -r operators/w /tmp/w-demo
arknights-distill --name W --slug w --output-dir /tmp/w-demo --step full --skip-fetch
```

产物写在 `/tmp/w-demo`：11 个脚本产物（含 `meta.json` 与 `SKILL.md`）加一个 `versions/` 归档。要做真实还原，用 `--step fetch` 自己抓完整语料。

> [!NOTE]
> `operators/` 下的两个档案已用 v3.8.0 重新生成：W 55 行（`rhodes` 现时 + `babel` 履历）、特蕾西娅 47 行（`babel`），
> 数据均从 PRTS 重抓，模板残留为 0。想复现上面的数字，直接跑 `--skip-fetch` 即可。
> 这里没有替换它们，是因为样例里的 `knowledge.md` / `persona.md` 属人工环节，离线重跑无法重建。

### 3. 蒸馏一个新角色

```bash
# 量化链路：抓取 → 标注 → 分析（这一步不需要模型）
arknights-distill --name 特蕾西娅

# 拿到 context.json / fingerprint.json 等证据后，用 AI Agent 按 tools/_prompts/ 的模板
# 生成 knowledge.md 与 persona.md（这一步需要模型）；data_injector 可把量化结论整理成注入片段
# 然后校验并写入（--strict 下无源文件可验证会直接失败）
arknights-distill --name 特蕾西娅 --step validate
arknights-distill --name 特蕾西娅 --step write
```

常用开关一览：

| 开关 | 作用 |
|---|---|
| `--step fetch\|annotate\|analyze\|validate\|write\|full` | 只跑某一步（默认 `full`） |
| `--skip-fetch` | 不联网，复用已有数据；同时置 `ARKNIGHTS_OFFLINE=1` |
| `--resume` | 断点续跑：检测已有产物并跳过，且会核对产物归属的角色 |
| `--dry-run` | 只打印计划，不执行 |
| `--strict` | 把降级当失败，用于 CI / 自动化 |
| `--discover BB` | 自动发现该前缀下的所有剧情页 |
| `--chapter 'DM-1 埋藏'` | 手动指定章节（可多次） |
| `--interactive` | 标注后逐条人工复核低置信时期行 |
| `--semantic` | 开启话语行为语义兜底（默认关闭，精度有限） |
| `--mode function` | 同进程调用各工具，便于调试 |
| `--output-dir` | 指定输出目录（默认 `operators/<slug>`） |

> [!TIP]
> `--step full` 在缺少 `knowledge.md` / `persona.md` 时只写目录骨架并跳过对应校验，**不会凭空生成**知识层与人格层。

### 4. 作为 Agent Skill 使用

适用于 Claude Code 及兼容 [AgentSkills](https://github.com/perkfly/ex-skill) 的客户端：

```bash
mkdir -p .claude/skills
git clone https://github.com/riceshowerX/arknights-operator-skill .claude/skills/create-operator

# 或全局安装（OpenClaw）
git clone https://github.com/riceshowerX/arknights-operator-skill ~/.openclaw/skills/arknights-operator-skill
```

在对话里触发：

```text
/create-operator                 # 新建角色档案
/te-lei-xi-ya                    # 召唤角色（Knowledge + Persona 双轨）
/te-lei-xi-ya-persona            # 仅人格层——她如何存在
```

### 5. 跑测试

```bash
python -m pytest tests/ -q                    # 668 passed
python -m ruff check tools/ tests/            # All checks passed
python -m mypy tools/                         # Success: no issues found
python -m pytest --cov=tools --cov-branch     # 覆盖率 71%
```

---

## 它是怎么工作的

<sub>脚本产出证据，Agent 产出文本，证据反测文本。</sub>

```mermaid
flowchart TB
    A[PRTS Wiki 公开页面]

    subgraph 量化["① 量化 —— Python 脚本，零依赖"]
        A -->|game_data_parser| B[operator_data.json]
        A -->|story_extractor| C[story_data.json]
        B --> D[context_annotator]
        C --> D
        D --> E[context.json]
        E --> F1[speech_act_analyzer]
        E --> F2[dialogue_fingerprint]
        E --> F3[relationship_graph]
        E --> F4[temporal_slicer]
    end

    subgraph 成文["② 成文 —— AI Agent"]
        F1 --> G[data_injector]
        F2 --> G
        F3 --> G
        F4 --> G
        G --> H[按 tools/_prompts/ 模板生成]
        H --> I[knowledge.md / persona.md]
    end

    subgraph 校验["③ 校验 —— 证据反测文本"]
        I --> J[canon_checker + persona_validator]
        J --> K[skill_writer + version_manager]
    end
```

这条分界线是刻意的：脚本不做创作，所以结果可复现、可测试；Agent 不碰原始数据，所以不会编造她没说过的话。

---

## 双轨架构

<sub>「她知道什么」和「她如何存在」分开建，才谈得上验证。</sub>

### Knowledge：她**知道**什么

事实、关系、时间线，按来源可信度排序。每条关键设定标注出处（语音 / 档案 / 剧情 / 活动），冲突时按来源优先级裁决，**不取平均**。

### Persona：她**如何存在**

五层优先级结构，冲突时**高层无条件覆盖低层**——这是角色在第 50 轮对话里还不崩坏的关键。

| 层级 | 内容 | 示例问题 |
|---|---|---|
| **Layer 0** | 核心性格（不可违背） | 她绝不会做什么？ |
| **Layer 1** | 身份与立场 | 她是谁、属于谁、站在哪一边？ |
| **Layer 2** | 表达风格 | 口头禅、句长、停顿、不同情绪下的语气 |
| **Layer 3** | 决策与判断 | 面对质疑、牺牲、背叛时怎么选？ |
| **Layer 4** | 关系行为 | 对挚友 / 对敌人 / 对陌生人分别怎么说话？ |

### 进化与纠错

| 触发 | 效果 |
|---|---|
| 「我有新资料」/ `/update-operator {slug}` | 追加资料，联动更新 Persona |
| 「她不会这样」/「她应该是……」 | 写入 Correction，立即生效，累计到 `meta.json` |
| `/operator-rollback {slug} {version}` | 回滚到历史版本 |

纠错记录是**受保护字段**：重跑生成流程不会清空你已经积累的偏好与印象（`ARKNIGHTS_META_RESET=1` 可强制重置）。

---

## 工具链

<sub>一排工具，每个只做一件事。</sub>

| 工具 | 职责 | 关键产物 |
|---|---|---|
| `game_data_parser` | 从 PRTS Wiki 提取角色基础资料 | `operator_data.json` |
| `story_extractor` | 提取结构化剧情对话，按章节推断时期 | `story_data.json` |
| `context_annotator` | 标注时期、场景、对话对象，并写出置信度 | `context.json` |
| `speech_act_analyzer` | 从「说了什么词」升级到「用这句话做什么事」 | `speech_act_profile.json` |
| `dialogue_fingerprint` | 8 维指纹：句长 / 停顿 / 自称 / 情绪词 / 修辞 / 称呼 / 意象 / 口头禅 | `fingerprint.json` |
| `relationship_graph` | 抽取关系网络、强度与跨时期轨迹 | `relationship_graph.json` |
| `temporal_slicer` | 按时期切片检测演变，不合格的切片拒绝出规则 | `temporal_slices.json` |
| `canon_checker` | 多来源设定交叉验证 | `validation.json` |
| `persona_validator` | 用真实台词反测人格一致性 | `persona_validation.json` |
| `data_injector` | 把量化结果格式化为 Prompt 可用的上下文 | 注入片段 |
| `skill_writer` / `version_manager` | 档案写入、版本归档与回滚 | `SKILL.md` / `versions/` |
| `pipeline` | 编排以上全部步骤 | 统一 CLI |

另有 4 个基础设施模块：`artifacts`（产物契约）、`assets`（资产定位）、`cli`（退出码规范）、`shared_utils`（原子写入 / 编码兼容 / ReDoS 防护）。

`semantic_matcher` 是实验模块，仅在 `--semantic` 时参与，设计见 [`docs/SEMANTIC_MATCHER_DESIGN.md`](docs/SEMANTIC_MATCHER_DESIGN.md)。

---

## 产物与可信度

<sub>每个结论都能追到「谁写的、怎么判的、有多信」。</sub>

脚本产物由 `tools/artifacts.py` 统一命名，避免上下游各写一套文件名。完整读写关系见 [`docs/ARTIFACTS.md`](docs/ARTIFACTS.md)。

**每行台词都带四件东西**：

```json
{
  "text": "……",
  "context": {
    "phase": "babel",
    "phase_source": "先验归属(干员默认)",
    "phase_confidence": "low",
    "phase_scope": "prior",
    "scene": "voice",
    "interlocutor": null
  }
}
```

| 字段 | 回答什么 |
|---|---|
| `phase` | 哪个时期 |
| `phase_source` | 怎么判的（行内证据 / 语料归属 / 先验归属） |
| `phase_confidence` | 有多可信（`high` / `medium` / `low`） |
| `phase_scope` | 结论粒度（`line` / `corpus` / `prior`） |

只有正则、**强时期标记**（特蕾西娅、伦蒂尼姆、塔露拉……）或章节代码命中，才算证据；只靠干员默认时期或整份语料聚类得出的，一律记 `low`。

下游据此打折：

- `temporal_slicer` 对低置信占比超过 50% 的切片**跳过时期对比**
- `data_injector` 不会把 `low` 当既成事实注入
- `--interactive` 是唯一的人工兜底，逐条复核 `low` / `unknown` 与 `corpus` 行（支持输入中文时期名）

> [!TIP]
> `--interactive` 适合少量关键角色，不适合批量。

---

## 工程质量

<sub>数字都能自己跑出来，不用信我。</sub>

| 项目 | 现状 | 怎么验证 |
|---|---|---|
| 测试 | **668 个用例全通过** | `python -m pytest tests/ -q` |
| 覆盖率 | **71%**（行 + 分支） | `pytest --cov=tools --cov-branch` |
| 覆盖率门禁 | CI `--cov-fail-under=66` | [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| 静态检查 | ruff 0 违规，`format --check` 通过 | `ruff check tools/ tests/` |
| 类型检查 | mypy 22 个文件 **0 错误**（CI 阻断项） | `python -m mypy tools/` |
| 依赖 | 运行期**零第三方依赖** | `dependencies = []` |
| 资产完整性 | 7 JSON + 7 Prompt 逐项点名校验 | `.github/scripts/check_packaged_assets.py` |
| CI | Linux（3.10–3.13）+ Windows（3.12），附 wheel/sdist 打包 | [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| 行为等价 | 重构前后用 golden 文件逐字段比对 | [`tests/test_regression_v360.py`](tests/test_regression_v360.py) |

<details>
<summary>分模块覆盖率（不必假装均匀）</summary>

| 覆盖较高 | | 覆盖偏低 | |
|---|---|---|---|
| `constants.py` | 100% | `story_extractor.py` | 55% |
| `data_injector.py` | 88% | `pipeline.py` | 59% |
| `context_annotator.py` | 87% | `game_data_parser.py` | 59% |
| `prts_client.py` | 86% | `dialogue_fingerprint.py` | 60% |
| `artifacts.py` | 82% | `version_manager.py` | 64% |

偏低的三个模块有共同原因：主入口 `main()` 的 argparse 分支、CLI 错误路径、以及需要联网的 PRTS 解析分支——这些靠单测覆盖成本高、收益低。

完整分模块数据见 [`tests/COVERAGE.md`](tests/COVERAGE.md)。

</details>

<details>
<summary>最近两轮全量代码审查修了什么</summary>

两轮逐文件审查共确认并修复 **19 个缺陷**，每个都补了回归测试：

- **P0 数据损坏**：`fetch_activity_info` 模板永不闭合（读穿到页面末尾，字段被后续模板覆盖）；`story_extractor` 的 `normalize_speaker_name` 已实现却从未接线，导致带括号注释 / 别名的目标台词被静默丢弃
- **P1 可信度**：`_inference_scope` 泄漏进 `context.json`；`data_injector` 把错误文案写进 `--output`；`dialogue_fingerprint` 缺资产自检；运行时资产清单与打包清单漂移
- **P1 健壮性**：6 个工具对缺失 / 畸形输入抛裸 traceback（退出码 1，应为 2）；`pipeline` 模块级模式被后建的 runner 覆盖
- **P2 契约与一致性**：用法错误退出码 1→2；`top_relations` 置信度排序反了；两套矛盾的 slug 校验；`canon_checker` 两条路径否定词表不一致

逐条细节见 [CHANGELOG.md](CHANGELOG.md)。

</details>

---

## 还原度与局限

<sub>自评 70–80%，短板写在这里而不是藏起来。</sub>

| 维度 | 还原度 | 说明 |
|---|---|---|
| 事实性 | ~90% | 种族、阵营、身份、核心事件，多来源交叉验证 |
| 语言风格 | ~75–85% | 指纹量化 + 数据注入，能「像」但不算「是」 |
| 关系 | ~65–75% | 关系类型 + 强度 + 证据条数，依赖文本里的明确表述 |
| 情感深度 | ~50–60% | 词典 + 上下文分类，抓不住矛盾情感 |
| 决策逻辑 | ~40–50% | 只能给倾向，给不出因果 |

按影响排序的具体短板：

1. **阶段推断是「档案时间线 + 行级证据」两级，不是剧情对齐。** 角色主时期由档案里的现时锚点决定（W→`rhodes`），单条台词只有在命中时期专有名词时才算行级证据（W 的 38 条语音里只有 1 条）。没有证据的行标 `corpus` 而不是编一个时期，所以 `phase_distribution` 里 `rhodes` 占多数——它描述的是「角色现在在哪」，不是「这句话发生在哪」。一句话跨越两个时期时（「在切尔诺伯格，赦罪师带走了她」）会标 `low` + 「时期冲突」，不当铁证。
2. **语音文本多于剧情文本，带来场景偏差。** 语音是独白式、短句、对玩家说话；剧情里她才真正与人交锋。语料比例失衡时，人格会偏向「语音里的她」。
3. **关系抽取受名库限制。** 自 v3.6.1 起有三层证据（说话人限定 / 行内对话对象 / 同行提及），但称呼不在 `operator_db.json` 里仍会漏检，可用 `--operator-db` 补。
4. **含蓄、反讽、留白抓不住。** 词典方法对「说反话」几乎无能。`--semantic` 提供原型句相似度兜底，但实测精度不够（「你会感染的」会被判成宽慰），所以**默认关闭**，标签也不进画像统计；这类表达仍然需要人工复核。
5. **话语行为标签覆盖率约一半。** W 的 46 条非档案行里有 24 条能命中规则，其余空白——空白是如实结果，不是漏算。

完整评估、算法依据与对话测试记录见 [`docs/FIDELITY.md`](docs/FIDELITY.md)。

---

## 常见问题

<details>
<summary><b>需要 API Key 吗？</b></summary>

分两件事。跑工具链（抓取 / 标注 / 分析 / 校验）不需要：它不调用 LLM，也不产生 token 费用。生成 `knowledge.md` / `persona.md` 需要 AI Agent——那一步需要模型访问权限，用现成客户端或自己的 API Key 都行。「零依赖」指 Python 运行时依赖为零，不是「不需要模型」。
</details>

<details>
<summary><b>为什么很多行的 <code>phase_confidence</code> 是 <code>low</code>？</b></summary>

因为那条台词本身没有时期证据。正则、强时期标记（特蕾西娅、伦蒂尼姆、塔露拉……）、章节代码命中才算证据；只靠干员默认时期或整份语料聚类归到某个时期的，一律记 `low`，`phase_source` 写「先验归属」。这不是没修好，而是把「判出来的」和「分配出来的」分开，下游据此打折。
</details>

<details>
<summary><b>为什么 <code>temporal_slices.json</code> 有时一条规则都没有？</b></summary>

`rules_skipped` 会写明原因，常见两类：可判定的时期切片少于 2 个；或某个切片的低置信占比超过 50%（多数行只是默认时期归属）。旧版在这种情况下会用默认归属硬凑差分，v3.7.0 起不再生成。
</details>

<details>
<summary><b>为什么 <code>relationship_graph.json</code> 里没有边？</b></summary>

完整边在 `context.json` 的 `annotated_relations`，图只放计数、轨迹与 `summary`。语料很少、或文本里的称呼不在名库中时可能得到空图，可用 `--operator-db` 补名库——这是数据覆盖限制，不是运行失败。
</details>

<details>
<summary><b>没有网络怎么办？</b></summary>

用 `--skip-fetch` 复用已有数据（同时会置 `ARKNIGHTS_OFFLINE=1`，跳过所有辅助联网查询）；或手工把 `story.json` / `story_data.json` 放进输出目录（旧文件名会自动识别并提示）。
</details>

<details>
<summary><b>Windows 上能跑吗？</b></summary>

可以，CI 有 `windows-latest` 任务。控制台 GBK 编码、文件 BOM 都已处理（`read_text_utf8` 兼容 UTF-8 / UTF-8 BOM / GB18030）。
</details>

<details>
<summary><b>支持哪些角色？</b></summary>

任何在 PRTS Wiki 有页面的角色。对只出现在支线、台词极少的角色，可用 `--discover` 只提取台词。
</details>

<details>
<summary><b>会修改游戏文件或访问账号吗？</b></summary>

不会。只读取公开的 PRTS Wiki 页面，不涉及登录，不写入游戏目录。
</details>

<details>
<summary><b>数据会跟着游戏更新吗？</b></summary>

不会自动更新。语料是你运行时抓取的，活动与剧情更新后重跑 `--step fetch` 即可。
</details>

<details>
<summary><b>能商用吗？</b></summary>

不能。代码是 MIT，但《明日方舟》的文本与设定版权归鹰角网络，仓库里的数据仅用于学习与研究。详见[免责声明](#免责声明)。
</details>

---

## 项目结构

```text
.
├── tools/                  # 全部 Python 工具（运行期零第三方依赖）
│   ├── pipeline.py         # 编排入口
│   ├── artifacts.py        # 产物契约（文件名唯一来源）
│   ├── assets.py           # 资产定位（wheel / 源码 / 环境变量）
│   ├── cli.py              # 统一退出码 0/1/2
│   ├── _data/              # 领域资产 7 个（词典、规则、schema、名库）
│   └── _prompts/           # 给 AI Agent 的生成模板 7 个（随 wheel 分发）
├── operators/              # 已蒸馏的角色档案（含两个演示样例）
├── tests/                  # 668 个用例 + 覆盖率基线
├── docs/                   # 设计与产物文档
├── SKILL.md                # Agent 使用协议
├── AGENTS.md               # 工程约定（给贡献者与 Agent）
└── CHANGELOG.md
```

---

## 文档

| 文档 | 给谁看 |
|---|---|
| [SKILL.md](SKILL.md) | 想在 Agent 里调用这个 Skill 的人 |
| [AGENTS.md](AGENTS.md) | 想改代码 / 加角色的贡献者 |
| [docs/ARTIFACTS.md](docs/ARTIFACTS.md) | 想知道每个产物谁写谁读的人 |
| [docs/FIDELITY.md](docs/FIDELITY.md) | 想知道还原度怎么算出来的人 |
| [docs/SEMANTIC_MATCHER_DESIGN.md](docs/SEMANTIC_MATCHER_DESIGN.md) | 想了解语义兜底设计的人 |
| [CHANGELOG.md](CHANGELOG.md) | 想知道改了什么的人 |
| [tests/COVERAGE.md](tests/COVERAGE.md) | 关心测试与覆盖率基线的人 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 准备提 PR 的人 |

---

## 路线图

| 优先级 | 事项 | 状态 |
|---|---|---|
| P1 | 关系抽取召回（对话对象 / 共现 / 说话人限定三层证据） | ✅ v3.6.1 |
| P1 | 阶段推断带置信度，下游拒绝伪对比 | ✅ v3.7.0 |
| P1 | 角色主时期改用档案时间线 + 粒度标注（`phase_profile` / `phase_scope`） | ✅ v3.8.0 |
| P1 | 两轮全量代码审查：19 个缺陷修复 + 94 个回归用例 | ✅ 已完成 |
| P2 | 语义兜底精度（TF-IDF 对中文短句区分力不足，现仅作可选） | 待换模型 |
| P2 | 阶段推断接入剧情时间线，替代词表 | 待设计 |
| P2 | `story_extractor` / `pipeline` 覆盖率提升（55% / 59%） | 待做 |
| P3 | 更多角色样例、跨阵营回归语料 | 欢迎贡献 |

想认领其中任何一项，先在 Issue 里说一声，避免撞车。

---

## 贡献

欢迎 Issue 与 PR。动手前请读 [CONTRIBUTING.md](CONTRIBUTING.md)——里面写了开发环境、测试要求（**不接受为通过而改断言的 PR**），以及新增角色 / 数据源的步骤。

如果这个项目帮你省下了时间，点一个 ⭐ 是最直接的支持；发现问题请开 Issue，附上角色名与复现命令即可。

参与本项目即表示同意遵守 [行为准则](CODE_OF_CONDUCT.md)。安全问题请走 [SECURITY.md](SECURITY.md)，不要开公开 Issue。

---

## 免责声明

- 本项目是**非官方同人项目**，与鹰角网络（Hypergryph）无任何关联，未获其授权或认可。
- 《明日方舟》及其角色、文本、设定的版权归鹰角网络所有。本仓库仅存储由公开 Wiki 整理的结构化数据，用于学习与研究。
- 仓库内两个样例为**格式演示用摘录**（`operators/w` 55 行、`operators/te-lei-xi-ya` 47 行），不含完整语料；完整数据请自行抓取。如权利人认为仍有不当，请开 Issue，我们会在确认后立即移除。
- **禁止商用**，禁止用于冒充官方、误导他人或任何违法用途。
- 生成的角色档案可能与官方设定存在偏差，请以官方内容为准。
- 代码以 MIT 协议开源；游戏文本与设定的权利归原权利人。

---

## 许可证

[MIT](LICENSE) © 2024–2026 Arknights Operator Skill Project

## 致谢

架构参考 [ex-skill](https://github.com/perkfly/ex-skill) 与 [colleague-skill](https://github.com/titanwings/colleague-skill)；数据来自 [PRTS Wiki](https://prts.wiki/) 与所有维护它的编辑者。

<div align="center">

<sub>每一个灵魂都值得被铭记——即使泰拉大陆的伤痕终将愈合，那些曾为我们而战的名字，不应随风消逝。</sub>

</div>
