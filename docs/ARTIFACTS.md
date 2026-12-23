# 产物契约（ARTIFACTS）

> 单一来源：[`tools/artifacts.py`](../tools/artifacts.py)。本文是它的人类可读版；
> 两者不一致时，以代码为准并请提 Issue。自检命令：`python tools/artifacts.py`。

## 1. 为什么需要契约

v3.6.0 之前的三个 P0 缺陷全部源于**契约漂移**——同一个文件名在多个模块里各写
一遍字面量：

| 事故 | 根因 |
|---|---|
| 剧情语料 100% 丢失 | `story_extractor` 写 `story_data.json`，`pipeline` 读 `story.json` |
| 分析结果全丢 | 4 个分析工具只 `print` 不落盘，`data_injector` 按文件名去读 |
| `--resume` 误判 | `analyze` 的完成判据挂在 `context.json`（那是 `annotate` 的产物）上 |

把文件名收敛到 `artifacts.py` 后，`grep ARTIFACT tools/` 即可穷举全部读写点。

## 2. 产物总表

`operators/<slug>/` 下的全部文件：

| 文件 | 写入者 | 主要读取者 | 所属步骤 | 说明 |
|---|---|---|---|---|
| `operator_data.json` | `game_data_parser` | `context_annotator`、`canon_checker` | fetch | PRTS 基础资料 |
| `story_data.json` | `story_extractor` | `context_annotator` | fetch | 结构化剧情对话 |
| `context.json` | `context_annotator` | 4 个分析工具、`data_injector` | annotate | 语境化数据模型；每行的 `context` 含 `phase` / `phase_source` / `phase_confidence`（v3.7.0），`relationship_graph` 会把 `annotated_relations` **回写**进此文件 |
| `fingerprint.json` | `dialogue_fingerprint` | `data_injector` | analyze | 8 维语言指纹 |
| `speech_act_profile.json` | `speech_act_analyzer` | `data_injector` | analyze | 话语行为画像 |
| `relationship_graph.json` | `relationship_graph` | `data_injector`（优先读它，回退 `context.json`） | analyze | 自包含关系图谱报告：内嵌完整 `annotated_relations` 与 `global_graph`（同时兼容回写 `context.json`），含 `summary`、边/节点计数、`inferred_edges` |
| `temporal_slices.json` | `temporal_slicer` | `data_injector` | analyze | 时序切片与语言演变；`rules_skipped` 说明「为什么没有规则」，`slices[].phase_eligibility` 记录低置信占比 |
| `validation.json` | `canon_checker` | AI Agent | validate | 多来源设定交叉验证 |
| `persona_validation.json` | `persona_validator` | AI Agent | validate | 人格一致性评分 |
| `meta.json` | `skill_writer` / `version_manager` / `pipeline` | 全部写入步骤 | write | 元数据；**字段级 merge**（v3.6.0 起），`ARKNIGHTS_META_RESET=1` 恢复覆盖语义；含交付状态 `delivery_status`（见第 7 节） |
| `SKILL.md` | `skill_writer` | Agent 客户端 | write + `run_full` 收尾刷新 | **可挂载的角色 Skill 入口**：标准 frontmatter（仅 `name`/`description`）、入戏指令、加载顺序、冲突优先级、Layer 0/5 底线速览与对话红线（见第 7 节） |
| `knowledge.md` | **AI Agent**（非脚本） | `context_annotator`、`skill_writer` | 人工步骤 | 依据 `tools/_prompts/knowledge_builder.md` 并优先参考 `agent_brief.md` 生成 |
| `persona.md` | **AI Agent**（非脚本） | `persona_validator`、`skill_writer`、`agent_brief` | AI 成文步骤 | Layer 0 核心 + Layer 1–5 + `Correction` 纠错层 |
| `versions/` | `version_manager` | 回滚命令 | write | 历史版本归档 |
| `agent_brief.md` | `agent_brief`（由 `pipeline` 收尾自动生成） | AI Agent | 派生产物（不入 `STEP_ARTIFACTS`） | **证据简报**（v3.9.0 新增）：写作硬契约、基础资料卡、上轮校验修订清单、量化约束、按对象/行为/场景分层抽样的原声台词证据库、时间线骨架 |

旧名兼容：`story.json` 是 `story_data.json` 的**只读别名**（`LEGACY_ALIASES`），
读取端双读并告警，写入端永远写新名。

## 3. 步骤 → 产物判据（`--resume` 语义）

| 步骤 | 完成判据（全部存在且非空才跳过） |
|---|---|
| `fetch` | `operator_data.json` |
| `annotate` | `context.json` |
| `analyze` | `fingerprint.json` + `speech_act_profile.json` + `temporal_slices.json` + `relationship_graph.json` |
| `validate` | **空（永不跳过）** |
| `write` | `meta.json` + `SKILL.md` + `knowledge.md` + `persona.md`（均非空） |

`write` 要求四个文件都存在且非空的原因：骨架文件（`meta.json` + `SKILL.md`）由脚本创建，
而 `knowledge.md` / `persona.md` 由 AI Agent 依据 Prompt 撰写。若只看骨架，`--resume`
会把「只有骨架、正文缺失」的目录误判为 write 已完成而永远跳过。

`validate` 判据为空的原因：strict 模式下校验可能被合法跳过，用产物判定会误跳。
这是 v3.6.0 修复 P1-2（`--resume` 永远跳过 analyze）时定下的口径。

## 4. analyze 步骤的工具接线

`pipeline` 按 `ANALYZE_TOOLS` 驱动，每个工具结束后校验「文件存在且 `st_size > 0`」：

| 工具 | 输出参数 | 产物 |
|---|---|---|
| `speech_act_analyzer` | `--output-profile`（注意：与其余三个不同） | `speech_act_profile.json` |
| `dialogue_fingerprint` | `--output` | `fingerprint.json` |
| `relationship_graph` | `--output` | `relationship_graph.json` |
| `temporal_slicer` | `--output` | `temporal_slices.json` |

校验失败行为：`--strict` 下该步失败（退出码非 0）；非 strict 下 `logger.warning` 继续。

## 5. 资产与模板（随包分发）

| 目录 | 内容 | 解析入口 | 环境变量覆盖 |
|---|---|---|---|
| `tools/_data/` | 7 个 JSON：`operator_db` / `emotion_lexicon` / `speech_act_rules` / `speech_act_prototypes` / `misconceptions` / `context.schema` / `pinyin_map` | `assets.data_dir()`（四级回退） | `ARKNIGHTS_DATA_DIR` |
| `tools/_prompts/` | 7 个模板 md（v3.6.1 起随 wheel 分发） | `assets.prompts_dir()`（三级回退，兼容旧仓库根 `prompts/`） | `ARKNIGHTS_PROMPTS_DIR` |

CI 与 Release 工作流对两者都有**逐项点名断言**（`.github/scripts/check_packaged_assets.py`：
7 JSON + 7 md，缺哪个报哪个），发出一个「装完就崩」的包会直接失败。
运行时另有 `cli.require_assets()` 在各 CLI 入口做同样的自检，
其清单 `assets.REQUIRED_DATA_FILES` 与打包清单**必须逐项一致**
（`tests/test_packaging.py` 会断言不漂移）。

## 6. 关系图谱的边类型（v3.6.1 起）

`context.json` 的 `annotated_relations` 中，边的 `type` 有三类来源，
`sources` 字段统一为**证据台词行 id**（可回溯）：

| type | 证据 | 置信度口径 |
|---|---|---|
| 关键词类型（`trust` / `comrade` / `opponent` 等） | 通用 `RELATIONSHIP_PATTERNS` 命中（需双名共现） | 关键词命中次数 |
| 说话人类型（同上，经 `_SPEAKER_PATTERNS` 第一人称限定） | 「我的战友」「教导我」等说话人表述 | 同上 |
| `dialogue` | 行内 `interlocutor`（元数据级：她直接对谁说） | 证据条数：≥4 high / ≥2 medium |
| `mention` | 同行文本提及已知角色（纯共现） | 证据条数：≥6 high / ≥3 medium |

已有语义边的对不再重复产 `mention`；`dialogue` 保留（直接对话是独立证据）。
输出全为 0 边时 `relationship_graph.json` 会带 `inferred_edges: 0` 并打告警，
便于区分「语料不足」与「运行失败」。

## 7. 证据简报、`SKILL.md` 刷新与交付状态（v3.9.0）

### 7.1 `agent_brief.md` 与派生刷新

- `agent_brief.md` 是写给 AI Agent 看的**证据输入简报**，不是机器校验产物，因此刻意**不加入**
  `artifacts.py` 的 `STEP_ARTIFACTS`（不干扰 `--resume` 判据）。
- `pipeline.py` 在 `run_full()` 收尾（以及 `step_write` 内）自动调用 `agent_brief.build_agent_brief`
  和 `skill_writer.refresh_skill_md_from_artifacts`：
  - 即使正文补齐后 `--resume` 跳过了 `write` 步骤，只要执行的是 `full` 流程，收尾仍会重算简报并把最新
    `persona.md` 的 Layer 0 / Layer 5 规则同步进 `SKILL.md`；
  - `SKILL.md` 中的 `<!-- BEGIN SKILL BODY -->` … `<!-- END SKILL BODY -->` 标记**之外**的手写补充段落
    会被原样保留；不含标记的用户自定义 `SKILL.md` 默认不覆盖（`skill_md: "kept_user_custom"`）。

### 7.2 `meta.json` 的 `delivery_status` 三态

| 值 | 触发条件 | 含义与退出码 |
|---|---|---|
| `pending_ai_draft` | 非严格 `full` 运行完成数据与骨架阶段，但 `knowledge.md` / `persona.md` 尚未由 AI 写齐 | 正常人机交接态：非严格模式退出码 **0**（`--strict` 下为 **1**），`overall_status` 为 `awaiting_draft` |
| `skeleton_only` | 显式传入 `--allow-incomplete` | 用户主动要求仅交付骨架：退出码 **0**，`overall_status` 为 `skeleton_only`；`next_action` 仍指导如何补齐正文升级为正式版 |
| `ready` | 正文齐备且 `--resume` 重跑校验通过（非严格模式允许普通提示项，`--strict` 下须通过严格门禁） | 正式可交付：退出码 **0**，`overall_status` 为 `ready`，`next_action.action` 为 `done`，并移除 `missing_deliverables` |

### 7.3 `--status` 与 `--json` 状态契约

- `python3 tools/pipeline.py --status [--name 名称 | --slug slug | --output-dir 目录]`：
  **只读**输出美化 JSON（不写盘、不联网）；目录不存在时退出码 `1`，存在时退出码 `0`；
  不带 `--status` 又缺 `--name` 属于用法错误（退出码 `2`）。
- `python3 tools/pipeline.py ... --json`：stdout **最后一行**输出单行 JSON（前面仍有人类可读日志，
  机器解析时取最后一行 `json.loads` 即可）。字段说明：
  - `status`：本次运行终态（`full` 下为 `completed` / `awaiting_draft` / `skeleton_only` / `failed`；单步下为 `completed` / `failed`）；
  - `overall_status`：按磁盘产物计算的客观交付进度（`in_progress` / `awaiting_draft` / `skeleton_only` / `needs_revision` / `ready`）；
  - `next_action`：下一步动作枚举 `run_pipeline` / `compose_draft` / `revise_and_revalidate` / `done` 及对应命令。

