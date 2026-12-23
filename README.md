<div align="center">

<img src="docs/assets/icon.png" width="96" alt="Arknights Operator Skill icon">

# Arknights Operator Skill

**把 PRTS 公开语料蒸馏成可量化、可验证、可回滚的《明日方舟》干员人格档案与 Agent Skill**

[English](README_EN.md) · [SKILL.md（Skill 入口）](SKILL.md) · [产物契约](docs/ARTIFACTS.md) · [还原度实测](docs/FIDELITY.md) · [更新日志](CHANGELOG.md)

<p>
  <a href="https://github.com/riceshowerX/arknights-operator-skill/actions/workflows/ci.yml"><img src="https://github.com/riceshowerX/arknights-operator-skill/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/riceshowerX/arknights-operator-skill/releases"><img src="https://img.shields.io/github/v/release/riceshowerX/arknights-operator-skill?display_name=tag&label=release&color=2563EB" alt="Release"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.10%20%E2%80%93%203.13-2563EB.svg" alt="Python"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/runtime%20deps-0-0F172A.svg" alt="Zero runtime dependencies"></a>
  <a href="tests/"><img src="https://img.shields.io/badge/tests-709%20passed-059669.svg" alt="Tests"></a>
  <a href="tests/COVERAGE.md"><img src="https://img.shields.io/badge/coverage-67.84%25%20(gate%20%E2%89%A566%25)-059669.svg" alt="Coverage"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0F172A.svg" alt="License"></a>
</p>

<sub>Python 3.10+ · 运行期零第三方依赖 · 工具链不调用 LLM · MIT License · 非官方同人项目</sub>

</div>

---

## 目录

- [它解决什么问题](#它解决什么问题)
- [架构与数据流](#架构与数据流)
- [核心能力](#核心能力)
- [快速开始](#快速开始)
  - [安装](#1-安装)
  - [30 秒离线体验（不联网）](#2-30-秒离线体验不联网不写仓库目录)
  - [蒸馏一个新角色（完整流程）](#3-蒸馏一个新角色完整流程)
  - [作为 Agent Skill 使用](#4-作为-agent-skill-使用)
- [CLI 与环境变量](#cli-与环境变量)
- [产物契约与退出码](#产物契约与退出码)
- [工程质量与测试](#工程质量与测试)
- [还原度与已知边界](#还原度与已知边界)
- [文档导航](#文档导航)
- [许可证与版权](#许可证与版权)

---

## 它解决什么问题

让大模型扮演《明日方舟》干员时，常见方案各有短板：

| 常见做法 | 短板 | 本项目的做法 |
|---|---|---|
| 写一段很长的 system prompt | 设定、口癖、关系混在一堆，模型按概率挑着遵守 | **Knowledge / Persona 双轨分离**：事实归 `knowledge.md`，行为归 `persona.md`（Layer 0 核心 + Layer 1–5 分层 + Correction 纠错层） |
| 纯手写角色卡 | 凭语感写，改一处通读全文，不知道有没有写偏 | **从原声台词量化**：8 维语言指纹、9 种话语行为分布、关系强度与跨期演变先从真实台词统计出来 |
| 把 Wiki 全文塞进上下文 | 背景故事淹没说话风格，token 成本高且信号被稀释 | **先降维再注入**：`data_injector` 把指纹、画像、关系图谱格式化成紧凑的数据约束块 |
| LoRA / 微调 | 训练成本、黑盒不可解释、改了难回滚 | **零训练**：全部是纯文本与 JSON，可 diff、可 review，自带含 `context.json` 的版本快照与回滚 |

### 一句话边界

| 维度 | 事实 |
|---|---|
| **是什么** | 一条「Python 量化工具链 + AI Agent 成文模板 + Python 反向校验器」组成的角色蒸馏流水线，仓库根目录本身也是一个符合 Agent Skills 规范的 `create-operator` Skill |
| **不是什么** | 不是聊天前端、不调用大模型接口（工具链 0 token 成本）、不替你扮演角色、不承诺 100% 官方口径 |
| **运行期依赖** | **0 个第三方包**（仅 Python ≥3.10 标准库；HTTP 用 `urllib.request`）。可选 `.[dev]` 只用于测试与静态检查 |
| **哪一步需要模型** | `knowledge.md` 和 `persona.md` 的正文由 AI Agent（Claude Code 或其他支持 Skill 的客户端）按 `tools/_prompts/` 模板撰写；其余抓取、标注、统计、校验全部由 Python 完成 |

---

## 架构与数据流

流水线把「可客观统计的」交给 Python，把「需要语言表达的创作」交给 AI，最后再用 Python 拿真实台词把写出来的东西测一遍：

```mermaid
flowchart LR
    subgraph S1["① 抓取 fetch（Python）"]
        A1["game_data_parser.py<br/>语音 / 档案"] --> C1["operator_data.json"]
        A2["story_extractor.py<br/>主线 / 活动剧情"] --> C2["story_data.json"]
    end

    subgraph S2["② 标注 annotate（Python）"]
        B1["context_annotator.py<br/>场景 · 对象 · 时期推断<br/>--interactive 人工复核"] --> D1["context.json"]
    end

    subgraph S3["③ 量化 analyze（Python）"]
        E1["8 维语言指纹"] --> F1["fingerprint.json"]
        E2["9 类话语行为画像"] --> F2["speech_act_profile.json"]
        E3["关系网络与演变"] --> F3["relationship_graph.json"]
        E4["时序切片与效应量"] --> F4["temporal_slices.json"]
    end

    subgraph S4["④ 成文（AI Agent）"]
        G1["按 _prompts/knowledge_builder.md"] --> H1["knowledge.md"]
        G2["按 _prompts/persona_builder.md"] --> H2["persona.md"]
    end

    subgraph S5["⑤ 校验 validate（Python）"]
        I1["persona_validator.py<br/>拿原声台词反测人格"] --> J1["persona_validation.json"]
        I2["canon_checker.py<br/>多来源设定与误区交叉核对"] --> J2["validation.json"]
    end

    subgraph S6["⑥ 落盘与快照 write"]
        K1["skill_writer.py → SKILL.md / meta.json"] --> L1["version_manager.py<br/>快照归档与回滚"]
    end

    S1 --> S2 --> S3
    S3 -- "data_injector 注入量化上下文" --> S4
    S4 --> S5 --> S6
    S6 -- "追加资料 / 对话纠正后 --resume" --> S2

    classDef blue fill:#EFF6FF,stroke:#2563EB,color:#1E3A8A,stroke-width:1px;
    classDef dark fill:#0F172A,stroke:#0F172A,color:#F8FAFC,stroke-width:1px;
    class A1,A2,B1,E1,E2,E3,E4,I1,I2 blue;
    class H1,H2 dark;
```

三个阶段的职责严格切开：

| 阶段 | 执行者 | 产物 | 为什么这样做 |
|---|---|---|---|
| **量化** | Python 脚本（纯标准库） | `context.json`、4 类画像 JSON | 可复现、有测试覆盖、不编造角色没说过的话 |
| **成文** | AI Agent | `knowledge.md`、`persona.md` | 自然语言表达交给模型，输入被约束在量化证据内 |
| **校验** | Python 脚本 | `persona_validation.json`、`validation.json` | 写完不是结束——用原声台词和设定来源反查，支持 `--strict` 阻断低质交付 |

---

## 核心能力

### 1. 8 维语言指纹（`dialogue_fingerprint.py`）

| 维度 | 提取的量化指标 |
|---|---|
| 1. 句式长度分布 | 百分位数（P25/P50/P75）、变异系数 CV、节奏稳定性判断 |
| 2. 停顿标记 | 省略号、破折号、问号、感叹号频率与模式 |
| 3. 自称模式 | 「我 / 吾 / 省略自称」等使用频率 |
| 4. 情感词汇 | 12 类情感加权密度（外置词典 `tools/_data/emotion_lexicon.json`，权重 0.5–1.5） |
| 5. 修辞模式 | 反问、排比、明喻、暗喻、设问频率 |
| 6. 称呼模式 | 对不同对话对象的称呼差异（亲昵 / 疏离 / 正式等） |
| 7. 自然意象 | 花、星空、大地等意象词频偏好 |
| 8. 口头禅 / 短语 | n-gram 频率自动发现标志性短语 |

支持传统模式（`--input` + `--format plain|prts-json|csv`）和语境化模式（`--context-json`）：后者按场景 / 对象 / 时期分片计算指纹，并给出与全局画像的差异（shifts）。

### 2. 9 种话语行为与行为链（`speech_act_analyzer.py`）

完整覆盖常量 `ACT_TYPE_LABELS` 的 **9 种**类型（规则资产 `speech_act_rules.json` 与代码内建兜底规则一致）：

| Key | 中文标签 | Key | 中文标签 | Key | 中文标签 |
|---|---|---|---|---|---|
| `invite` | 邀请/请求 | `commit` | 承诺/表态 | `presence` | 存在表达 |
| `evade` | 回避/转移 | `comfort` | 宽慰/安抚 | `directive` | 命令/指令 |
| `question` | 提问/反问 | `restrain` | 克制/隐忍 | `threat` | 威胁/挑衅 |

- **上下文感知**：结合前后文修正标签倾向与置信度（例如质问后的省略号更偏向回避）。
- **行为链挖掘**：识别典型交互序列（如 `question → evade → comfort`），产出可写进 Persona 的行为模式规则。
- **语义兜底默认关闭（`--semantic` 可选开启）**：TF-IDF 原型匹配对中文短句精度有限（实测会把「你会感染的」误判为宽慰），因此默认只走规则分类保证可信；手动开启时语义标签置信度上限 0.5，且**不混入画像统计**。

### 3. 关系图谱（`relationship_graph.py`）

- **实体识别与归一**：Aho-Corasick 多模式匹配；内置 33 个常见干员中文正名与别名映射（可通过 `--operator-db` 加载自定义 JSON 名库）；`normalize_name` 支持大小写不敏感查询、链式别名解析与环检测。
- **防误抽设计**：「兄长」「小兔子」等泛化称谓不会从普通叙述中误抽为角色实体；排除 ReDoS 风险正则。
- **关系量化**：12 种关系类型，综合共现频率、情感词密度与直接对话计算 **0.0–1.0 强度** 并保留证据行 ID；检测跨时期加深 / 疏远的演变轨迹。
- **双格式自包含产物**：语境化模式产出内嵌完整 `annotated_relations` 与 `global_graph` 的自包含 `relationship_graph.json`，同时把关系回写 `context.json` 供下游工具读取；传统模式支持 `--input`（纯文本/Markdown）并严格预检输入路径（缺失文件中文报错 + 退出码 2，无 traceback）。

### 4. 时期推断与时序切片（`phase_inferrer.py` · `temporal_slicer.py`）

- **时期推断**：内置主线章节与活动前缀映射（如第 8 章 `chernobog`、第 9 章 `resurrected`、`BB-` 系列映射 `babel`）；能识别「原巴别塔」「前整合运动」等**历史归属前缀**而不会误判当前阵营；`--interactive` 支持逐条人工复核低置信度与未知行。
- **时序切片**：按时期聚合句式长度、省略号、自称、话语行为等指标，内置纯标准库 Mann-Whitney U 显著性检验与 Cohen's d 效应量；**样本数 <5 条时标记不可靠**，并识别情感弧线趋势。

### 5. 双校验器：写完必须过关

**`persona_validator.py` — 人格一致性反测**

| 评分层 | 说明 | 核心权重 |
|---|---|---|
| Layer 0 | 核心人格 / 底线 | 0.35 |
| Layer 1 | 身份认知与立场 | 0.10 |
| Layer 2 | 表达风格（未出现的口头禅记中性 `not_observed`，不扣分） | 0.20 |
| Layer 3 | 互动与关系倾向 | 0.10 |
| Layer 4 | 场景差异 | 0.05 |
| Layer 5 | 边界与禁忌（同句同一禁忌只记一次违规，按禁忌通过率计分） | 0.20 |
| `style_consistency`（扩展） | 与同目录 `fingerprint.json` 风格指纹的数值一致性 | 0.15（仅有效时并入） |
| `relationship_tone`（扩展） | 对特定关系对象的语气是否匹配关系图谱 | 0.05（仅有效时并入） |

- 扩展维度只有产物存在且检查未被跳过时（`score` 有效、`skipped` 不为真、`testable_checks > 0`）才并入全局 `overall_score`，并按剩余有效层权重自动归一化——**缺失扩展产物时结果与原六层算法完全一致**。
- 行为一致性复核（`behavior_consistency`）属于交叉检查，只放入 `extended_checks` 展示，避免与 Layer 0/5 重复计分。
- `--strict`：当没有任何可自动评分规则（`scored_layers` 为空）或 `overall_score < 60` 时，写出报告后以退出码 **1** 结束。
- 空对话或错误结果**绝不覆盖**已有 `--output` 报告。

**`canon_checker.py` — 设定交叉验证**

- 按来源优先级对多份资料交叉核对设定冲突，识别内置常见误区（可用 `--misconceptions` 覆盖自定义库）。
- `load_sources` 默认遇到缺失文件立即抛错，**不再静默丢弃部分来源**（确需容错须显式 `skip_missing=True`）；CLI 默认预检所有来源路径。
- `--strict`：只要存在冲突（`conflicted > 0`）、误区警告、通用模式警告或角色一致性 `error`，在完整写出报告后以退出码 **1** 结束。

### 6. 为长期维护而生的工程细节

- **单一产物契约**：所有文件名集中在 `tools/artifacts.py`，消除「写 `story_data.json` 读 `story.json`」这类契约漂移（旧名 `story.json` 保留只读兼容）。
- **断点续传不误判**：`--resume` 按产物非空/非损坏 JSON 判断，不依赖会被原地回写的 `context.json` mtime。
- **缺正文不谎报完成**：完整 `full` 流水线在 `knowledge.md` / `persona.md` 未由 AI 写好时返回非 0，并把 `meta.json` 标记为 `delivery_status: "pending_ai_draft"`；显式加 `--allow-incomplete` 才允许骨架模式成功。
- **确定性 slug**：`to_slug` 使用随包内置的 GB2312 全量 6763 汉字拼音表与多音词组表（`tools/_pinyin_chars.py`）+ `pinyin_map.json`，运行时**不依赖、不导入 `pypinyin`**——装与不装结果 100% 一致。
- **版本可回滚**：`version_manager.py` 快照包含 `knowledge.md`、`persona.md`、`SKILL.md`、`meta.json`、`context.json`，回滚时同步恢复 `meta.version` 与语境数据；版本号按数值排序（`v1.2` 在 `v1.10` 前）。

---

## 快速开始

### 1. 安装

要求 **Python 3.10 或更高版本**（支持 3.10 / 3.11 / 3.12 / 3.13）。核心功能装完即用，**无需安装任何第三方运行时依赖**。

```bash
# 方式 A：克隆源码后以可编辑模式安装（推荐开发使用）
git clone https://github.com/riceshowerX/arknights-operator-skill.git
cd arknights-operator-skill
python3 -m venv .venv && source .venv/bin/activate
pip install -e .

# 方式 B：直接从 GitHub 安装（Windows PowerShell 激活虚拟环境：.venv\Scripts\Activate.ps1）
pip install "git+https://github.com/riceshowerX/arknights-operator-skill.git"

# 方式 C：不安装包，直接用 python3 tools/xxx.py 运行（纯标准库）
python3 tools/pipeline.py --help
```

安装方式 A / B 后会获得命令行入口 **`arknights-distill`**（等价于 `python3 tools/pipeline.py`）。
若要从 Release 页面下载 wheel 安装，直接 `pip install arknights_operator_skill-3.8.2-py3-none-any.whl` 即可。

### 2. 30 秒离线体验（不联网、不写仓库目录）

仓库自带特蕾西娅和 W 的已生成样例（位于 `operators/`）。下面三条命令全部离线运行，不会改动仓库里的文件：

```bash
# ① 用真实台词反测 W 的人设档案 → 实测 overall_score = 84.9（B 级）
python3 tools/persona_validator.py \
  --persona operators/w/persona.md \
  --context-json operators/w/context.json

# ② 把 W 的量化指纹与关系图谱注入为一段 Prompt 数据约束（输出到终端查看）
python3 tools/data_injector.py --slug w --section fingerprint --section relationships

# ③ 预览一次流水线执行计划（dry-run 不落盘、不抓取）
ARKNIGHTS_OFFLINE=1 python3 tools/pipeline.py --name W --slug w --skip-fetch --dry-run
```

也可以在离线模式下跑严格门禁（对 84.9 分的 W 同样返回退出码 0）：

```bash
python3 tools/persona_validator.py \
  --persona operators/w/persona.md \
  --context-json operators/w/context.json \
  --strict --output /tmp/w_validation.json
```

> 提示：加 `--strict` 不代表所有分数都通过——特蕾西娅自带样例当前反测为 `70.9`（C 级，≥60 因此 `--strict` 通过，但未达 B 级），报告中会列出具体未通过项供你在 `Correction` 层修正。

### 3. 蒸馏一个新角色（完整流程）

以干员「阿米娅」为例（需联网访问 PRTS Wiki，或在本地已有数据时加 `--skip-fetch`）：

```bash
# Step 1：抓取 + 标注 + 量化 + 生成 Skill 骨架
# 指定剧情页（可多次 --chapter），或者用 --discover 自动搜索活动关卡前缀（如 DM、BB、SV）
arknights-distill --name 阿米娅 \
  --chapter "7-10 暗淡者之火/BEG" \
  --chapter "M8-8 苏醒，浮出梦乡/BEG"

# 首次运行到 write 后：
# - 已生成 operators/<slug>/ 下的 operator_data.json、context.json、4 份画像 JSON、SKILL.md、meta.json
# - 由于 knowledge.md / persona.md 还没有 AI 正文，本次运行会返回退出码 1，
#   并在 meta.json 写入 delivery_status = "pending_ai_draft" 与 missing_deliverables
```

接着让 AI Agent 完成正文并续跑：

1. **AI 成文**：让 Agent（或直接参考 `tools/_prompts/knowledge_builder.md` 与 `persona_builder.md`）结合 `data_injector` 产出的量化上下文撰写 `operators/<slug>/knowledge.md` 和 `operators/<slug>/persona.md`（如果你把本仓库挂载为 Agent Skill，直接对它说「帮我创建一个明日方舟角色skill：阿米娅」，Agent 会按根 `SKILL.md` 自动串起整个流程，包括写正文和校验修改）。
2. **续跑校验与交付**（`--resume` 会跳过已完成的 fetch/annotate/analyze，重新执行 validate 和 write）：

   ```bash
   arknights-distill --name 阿米娅 --resume
   # 需要严格把关设定冲突与低分人格时追加 --strict
   ```

> **只想要骨架文件？** 加 `--allow-incomplete`，允许缺少 AI 正文时以骨架状态返回退出码 0。断点续传判据 `write` 要求 `meta.json` + `SKILL.md` + `knowledge.md` + `persona.md` **四个文件都非空**，因此只生成骨架绝不会被后续 `--resume` 误判为已完成。

常用抓取控制：

- `ARKNIGHTS_OFFLINE=1` 或 `--skip-fetch`：强制离线模式，使用本地已有数据，不发送任何 HTTP 请求。
- 历史遗留目录里若同时存在旧文件名 `story.json` 与新名 `story_data.json`，读取端优先读 `story_data.json` 并兼容回退 `story.json`（打印告警）。

### 4. 作为 Agent Skill 使用

本项目提供两种接入 AI 客户端的方式：

**方式一：把整个仓库当作 `create-operator` Skill 加载**

仓库根目录的 `SKILL.md` 就是一个完整的 Agent Skill（frontmatter `name: create-operator`，兼容 `name` / `description` / `allowed-tools` / `metadata` 规范）。在支持 Agent Skills 的客户端（如 Claude Code）中，将本仓库作为 skill 目录挂载或放入技能目录后，可直接触发：

| 触发指令 / 说法 | 作用 |
|---|---|
| `/create-operator`、`帮我创建一个明日方舟角色skill`、`我想蒸馏一个角色` | 全流程创建新角色 Skill |
| `/update-operator <slug>`、`我有新资料`、`这不对 / 她不会这样` | 进入进化模式：追加资料或写入对话纠正 |
| `/list-operators` | 列出已生成的角色 Skill |

**方式二：在自有 Agent 项目中引用生成的产物**

蒸馏产物默认存放在 `<项目根>/operators/<slug>/`（可用 `--base-dir` 或环境变量 `ARKNIGHTS_OPERATORS_DIR` 修改），目录内的 `SKILL.md` 是入口说明，`persona.md` 是人格约束，`knowledge.md` 是背景知识库。你也可以通过 `tools/data_injector.py` 把其中的量化数据段（`--section fingerprint|speech_acts|relationships|temporal|context`）嵌入任何自定义 Prompt。

---

## CLI 与环境变量

### 主入口 `arknights-distill`（`tools/pipeline.py`）

| 参数 | 取值 / 默认 | 说明 |
|---|---|---|
| `--name` | 必填 | 角色中文名（如 `特蕾西娅`） |
| `--slug` | 默认由名称生成 | 目录与标识 slug，自动做规范化与合法性校验 |
| `--step` | `fetch` / `annotate` / `analyze` / `validate` / `write` / `full`（默认 `full`） | 单独执行某一步或完整流程 |
| `--output-dir` | 默认 `operators/<slug>` | 指定输出目录 |
| `--skip-fetch` | flag | 跳过 PRTS 抓取，并在运行期间临时启用离线模式（结束后自动恢复原环境变量） |
| `--mode` | `subprocess`（默认） / `function` | 子进程隔离执行，或同进程函数调用（便于调试） |
| `--resume` | flag | 断点续传：跳过产物完整且非空的已完成步骤 |
| `--dry-run` | flag | 只打印执行计划，不运行 |
| `--interactive` | flag | 标注后逐条人工复核低置信度（`low`/`unknown`）与语料级时期归属行 |
| `--semantic` | flag | 为话语行为分析开启语义兜底（结果不进画像统计，见上文说明） |
| `--strict` | flag | 严格模式：剧情抓取失败、缺少源文件、分析失败或设定/人格校验不达标视为失败（返回非 0） |
| `--allow-incomplete` | flag | 允许缺少 AI 正文时以骨架状态成功结束（仅限骨架测试/预生成场景） |
| `--discover` | 前缀或活动名，如 `DM`、`生于黑夜` | 自动发现匹配的活动剧情子页面（自然排序、分页上限保护） |
| `--chapter` | 剧情页名，可重复传入 | 手动指定要抓取的剧情页面 |

### 独立工具一览（均可直接 `python3 tools/<名称>.py --help`）

| 脚本 | 作用 | 关键参数 |
|---|---|---|
| `game_data_parser.py` | 从 PRTS 或本地文件解析干员语音、档案与基础资料 | `--source prts\|local` `--name` `--file` `--output` `--slug-only` `--metadata-only` |
| `story_extractor.py` | 抓取并清洗剧情对话（支持 `/BEG`+`/END`、剧情跳转子页去重、多格式兼容） | `--character` `--chapter`（可多次）`--discover` `--output` |
| `context_annotator.py` | 合并语音与剧情，标注场景、对象与时期，写前做 Schema 校验 | `--operator-json` `--story-json`（可多次）`--output` `--knowledge-md` `--interactive` |
| `phase_inferrer.py` | 单条台词、章节或整份 `context.json` 的时期推断报告 | `--text` `--chapter` `--operator` `--context-json` |
| `dialogue_fingerprint.py` | 8 维语言指纹分析（支持分片对比） | `--input` `--format` 或 `--context-json` `--output` |
| `speech_act_analyzer.py` | 9 类话语行为标注、行为链与画像生成 | `--context-json` `--output-profile` `--semantic` |
| `relationship_graph.py` | 实体识别、12 类关系抽取、强度与演变计算 | `--context-json` 或 `--input` `--format markdown\|plain` `--operator-db` `--output` |
| `temporal_slicer.py` | 时序切片、显著性检验与演变规则生成 | `--context-json` `--output` |
| `data_injector.py` | 把量化 JSON 格式化为可注入 Prompt 的 Markdown | `--slug` `--base-dir` `--section`（可多次）`--output` |
| `persona_validator.py` | 用真实台词反测 Persona，输出六层 + 扩展融合评分 | `--persona` `--dialogues` `--format` 或 `--context-json` `--output` `--strict` |
| `canon_checker.py` | 多来源设定交叉核对与误区检测 | `--sources`（多个）`--misconceptions` `--output` `--strict` |
| `semantic_matcher.py` | 零训练 TF-IDF 语义原型（检索 / 聚类 / 查重） | `--corpus` `--query` `--top-k` `--mode search\|cluster\|duplicates` |
| `skill_writer.py` | 生成/合并 `SKILL.md` 与 `meta.json`、列出或删除角色 Skill | `--action create\|list\|delete` `--slug` `--force` `--base-dir` |
| `version_manager.py` | 版本快照备份、回滚（恢复正文与 `context.json`）、版本列表 | `--action backup\|rollback\|list` `--slug` `--version` `--backup` |

### 环境变量

| 变量 | 作用 |
|---|---|
| `ARKNIGHTS_OFFLINE` | 设为 `1` 时，`prts_client` 等入口不发网络请求，离线短路 |
| `ARKNIGHTS_OPERATORS_DIR` | 覆盖默认的角色输出根目录 `operators/` |
| `ARKNIGHTS_DATA_DIR` | 覆盖默认的内置数据目录 `tools/_data/`（自定义词典/名库/规则时使用） |
| `ARKNIGHTS_PROMPTS_DIR` | 覆盖默认的提示词模板目录 `tools/_prompts/` |
| `ARKNIGHTS_META_RESET` | 设为 `1` 时，`meta.json` 恢复整体覆盖写入；默认采用**字段级 merge**保留已有字段 |

---

## 产物契约与退出码

所有产物文件名与 `--resume` 判据的唯一代码来源是 `tools/artifacts.py`（人类可读版与详细字段说明见 [`docs/ARTIFACTS.md`](docs/ARTIFACTS.md)）。

### `operators/<slug>/` 标准产物

| 文件 | 写入者 | 所属步骤 | 说明 |
|---|---|---|---|
| `operator_data.json` | `game_data_parser` | fetch | PRTS 干员基础资料与语音/档案 |
| `story_data.json` | `story_extractor` | fetch | 结构化剧情对话（旧名 `story.json` 只读兼容） |
| `context.json` | `context_annotator`（及后续分析工具回写） | annotate | 语境化数据模型，每行 `context` 含 `phase` / `phase_source` / `phase_confidence`，并通过 Schema 校验 |
| `fingerprint.json` | `dialogue_fingerprint` | analyze | 8 维语言指纹（含语境分片） |
| `speech_act_profile.json` | `speech_act_analyzer` | analyze | 9 类话语行为画像与行为链 |
| `relationship_graph.json` | `relationship_graph` | analyze | 自包含关系图谱报告（内嵌 `annotated_relations` 与 `global_graph` 等） |
| `temporal_slices.json` | `temporal_slicer` | analyze | 时序切片指标、显著性与演变规则 |
| `validation.json` | **`canon_checker`** | validate | 多来源设定交叉验证报告 |
| `persona_validation.json` | **`persona_validator`** | validate | Persona 人格一致性评分报告 |
| `meta.json` | `skill_writer` / `version_manager` | write | 元数据（字段级 merge）；缺正文时含 `delivery_status: "pending_ai_draft"` |
| `SKILL.md` | `skill_writer` | write | 角色 Skill 入口文件（frontmatter 经 JSON 转义生成，安全合法） |
| `knowledge.md` | **AI Agent** | 成文（非脚本） | 角色知识库：背景、事件、关系、理念 |
| `persona.md` | **AI Agent** | 成文（非脚本） | 分层人格：Layer 0 核心 + Layer 1–5 + Correction 纠错层 |
| `versions/` | `version_manager` | write | 版本快照归档目录（`.gitignore` 默认忽略） |

### `--resume` 步骤完成判据

只有对应产物**存在且非空**（JSON 还要求可解析且为非空 dict）才跳过：

| 步骤 | 完成判据 |
|---|---|
| `fetch` | `operator_data.json` |
| `annotate` | `context.json`（且 slug 匹配、`annotated_lines` 为列表） |
| `analyze` | `fingerprint.json` + `speech_act_profile.json` + `temporal_slices.json` + `relationship_graph.json`（四个均为非空 dict） |
| `validate` | **永不跳过**（每次都重新执行校验，防止跳过 strict 门禁） |
| `write` | `meta.json` + `SKILL.md` + `knowledge.md` + `persona.md`（四个均非空） |

### 统一退出码

| 退出码 | 含义 |
|---|---|
| `0` | 成功（或默认非严格模式下完成但报告中有提示项） |
| `1` | 运行期失败、数据为空未写盘、`--strict` 下质量/设定/人格检查未过，或 `full` 流水线缺少 AI 正文 |
| `2` | 用法/参数错误或前置条件不满足（含输入文件缺失、非法 slug/版本号、资产自检失败、删除确认 `confirm_required`） |

### 仓库目录结构

```text
.
├── SKILL.md                  # create-operator：给 AI Agent 的完整工作流入口（本仓库即 Skill）
├── pyproject.toml            # 包元数据、零依赖声明、ruff/mypy/pytest/coverage 配置
├── tools/                    # 生产代码（纯 Python 标准库）
│   ├── pipeline.py           # 主流水线编排（安装后命令 arknights-distill）
│   ├── artifacts.py          # 产物文件名与步骤判据唯一真源
│   ├── assets.py / cli.py    # 资产自检加载与统一 CLI 约定（退出码 / 原子写 / UTF-8 输出）
│   ├── _data/                # 7 个随包分发的 JSON 资产（Schema、名库、规则、词典、拼音表等）
│   ├── _prompts/             # 7 个随包分发的 AI 成文/分析提示词模板
│   └── *.py                  # 抓取、标注、分析、校验、注入、版本管理各模块
├── operators/                # 自带示例角色产物（w、te-lei-xi-ya），也是默认输出目录
├── docs/                     # 产物契约、还原度实测、语义匹配设计文档与图标素材
├── tests/                    # 全量测试（当前 709 项用例通过）与覆盖率说明
└── .github/                  # CI、Release 工作流与打包资产逐项校验脚本
```

---

## 工程质量与测试

### 当前实测基线（v3.8.2）

| 检查项 | 工具 / 命令 | 结果 |
|---|---|---|
| 全量测试（纯标准库环境，不装 `pypinyin`） | `pytest` | **709 passed, 2 subtests passed** |
| 全量测试（安装 `pypinyin` 环境） | `pytest` | **709 passed, 2 subtests passed**（两种环境结果一致） |
| 覆盖率（分支覆盖开启） | `--cov=tools --cov-branch` | **67.84%**（语句 5281/7433，分支 2208/3606），CI 门禁 **`--cov-fail-under=66`** |
| Lint 与格式 | `ruff check` + `ruff format --check` | 0 错误，49 个文件格式全部合规 |
| 静态类型 | `mypy tools/` | 0 错误（23 个源文件） |
| JSON Schema（Draft 2020-12） | 自带两份 `context.json` 对照 `context.schema.json` | 均 0 错误 |
| Skill frontmatter | 官方 `quick_validate.py` | `Skill is valid!` |
| 打包与安装 | `python -m build`、`twine check`、`check_packaged_assets.py dist`、wheel 隔离安装 | 7 个 JSON + 7 个 Prompt 全部在包内，安装态运行自检通过 |

### CI 工作流（`.github/workflows/ci.yml`）

每次推送到 `main` 或发起 Pull Request 自动运行三类 job：

1. **`test`**：Ubuntu（Python 3.10 / 3.11 / 3.12 / 3.13）+ Windows（Python 3.12）矩阵，运行 `pytest --cov-fail-under=66`。
2. **`lint`**：Ubuntu 上运行 `ruff check`、`ruff format --check` 和 `mypy tools/`，全部阻断合并。
3. **`package`**：构建 wheel/sdist → `twine check` → 断言 7+7 领域资产齐全 → 安装 wheel 到临时目录并验证内置误区库可正常加载。

推送 `v*.*.*` 格式的 tag（需与 `pyproject.toml` 版本一致）会触发 `.github/workflows/release.yml` 自动构建并发布 GitHub Release 安装包。

### 本地一键复验

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

ruff check tools/ tests/ .github/scripts
ruff format --check tools/ tests/ .github/scripts
mypy tools/
pytest --cov=tools --cov-branch --cov-fail-under=66
```

---

## 还原度与已知边界

我们对「像不像」保持诚实。根据 [`docs/FIDELITY.md`](docs/FIDELITY.md) 的实测评估，综合还原度大致在 **70–80%**，不同维度差异很大：

| 维度 | 参考区间 | 主要原因 |
|---|---|---|
| 事实性还原 | ~90% | 依赖 PRTS 资料完整度 + `canon_checker` 交叉核对 |
| 表面语言模仿 | ~75–85% | 8 维指纹、口头禅 n-gram 与量化 Prompt 注入直接约束措辞 |
| 关系还原 | ~70–80% | 关系强度与对象差异化有效，但复杂剧情语境仍有边界 |
| 情感深度 | ~50–60% | 统计分布能反映倾向，难完全捕捉长篇人物弧光 |
| 决策还原 | ~40–50% | 模型学到的是「倾向」，不是角色本人的思考逻辑 |

**已知边界（使用前请知悉）**：

- **工具链不替代作者审美**：`knowledge.md` / `persona.md` 写得好不好，仍取决于 AI 模型能力和你对 `Correction` 层的持续纠正；项目提供的是证据、约束和纠错机制。
- **语料数量直接决定上限**：语音和剧情台词很少的干员，`--strict` 下的可测规则层可能偏少，时序切片会标记小样本不可靠——这是刻意设计的保守保护，不是故障。
- **TF-IDF 语义匹配只是可选原型**：`semantic_matcher.py` 与 `--semantic` 是零依赖实现，不等于句向量模型；默认配置优先保证标签可信度。
- **数据更新依赖 PRTS**：Wiki 模板结构变更或新章节上线时，抓取解析规则可能需要跟进维护。

---

## 文档导航

| 文档 | 内容 |
|---|---|
| [README_EN.md](README_EN.md) | English documentation |
| [SKILL.md](SKILL.md) | `create-operator` Agent Skill 工作流与触发指令（支持中英文） |
| [docs/ARTIFACTS.md](docs/ARTIFACTS.md) | 全部产物的字段、读写方、`--resume` 判据与关系边类型契约 |
| [docs/FIDELITY.md](docs/FIDELITY.md) | 还原度实测数据与机制说明 |
| [docs/SEMANTIC_MATCHER_DESIGN.md](docs/SEMANTIC_MATCHER_DESIGN.md) | 语义匹配模块设计与取舍 |
| [AGENTS.md](AGENTS.md) | 面向代码贡献 Agent 的仓库地图与架构约定 |
| [tests/COVERAGE.md](tests/COVERAGE.md) | 覆盖率运行方式与当前基线快照 |
| [CHANGELOG.md](CHANGELOG.md) | 版本变更记录（含 `3.8.2` 两轮审查修复明细） |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | 贡献流程与社区行为准则 |
| [SECURITY.md](SECURITY.md) | 安全问题反馈渠道与策略 |

---

## 许可证与版权

- **代码许可证**：本项目源码以 [MIT License](LICENSE) 开源，可自由使用、修改和分发。
- **非官方声明**：本项目是非官方同人开发工具，与鹰角网络（Hypergryph）无隶属或背书关系。
- **游戏 IP 与文本版权**：《明日方舟》（Arknights）及相关角色名称、设定、剧情文本、语音等著作权归**上海鹰角网络科技有限公司**所有。从 PRTS Wiki 获取的数据同时受其站点规则及内容贡献者许可约束；请合理控制抓取频率，避免对站点造成压力，并自行遵守所在地法律法规与平台条款。
