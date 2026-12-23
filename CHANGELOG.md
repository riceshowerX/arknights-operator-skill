# Changelog

本文件记录 arknights-operator-skill 的版本变更。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

---

## [3.9.1] — 2026-12-23

独立深度终审与全面加固版本。在 v3.9.0「单主干 · 证据驱动」架构之上，对全部 24 个工具模块逐一复审源码、
运行 Fuzz 脏数据注入与 CLI 端到端攻击测试，修复 **50+ 处真实缺陷**（涵盖状态机自相矛盾、解析器误覆盖用户手写内容、
正文/旁白污染、跨模块 `context: null` 连环崩溃、设定交叉验证单来源自证等问题），并开启 mypy `check_untyped_defs = true`。
全量测试从 735 项扩展至 **810 项**（新增 `tests/test_audit_v391.py` 75 项离线回归测试，在修复前代码上反向验证 56 项失败），
综合覆盖率由 72.64% 提升至 **74.73%**；`LAYER_WEIGHTS` 权重、`overall_score` 公式、内置误区 4 条 M001–M004 等核心产品契约保持不变。

### Fixed
- **流水线状态与交付一致性（`pipeline.py`）**：
  - `collect_pipeline_status` 不再把「从未校验（缺 `persona_validation.json` / `validation.json`）」或「报告早于正文（过期）」判为 `ready`；
  - 校验判定新增拦截：误区命中（兼容顶层列表与 `summary.misconception_warnings` 嵌套计数）、通用句式警告、`character_consistency_issues` 中 `severity == "error"` 计数、`overall_score` 为 `NaN`/`inf` 或缺失（兼容 `score` 键回退），与 `canon_checker --strict` 及 `persona_validator` 口径对齐（warning 级一致性提示不误伤）；
  - `run_full()` 收尾与 `step_validate()` 同步上述口径：非严格模式仍保持 `run_full() -> True` 与 `status="completed"` 布尔契约，但 `meta.json` 的 `delivery_status` 如实写为 `needs_revision` 并记录 `validation_issues`（消除 meta 写 `ready` 而 `--status` 报 `needs_revision` 的自相矛盾）；`step_validate` 在严格模式下也会拦截 `persona_validation.json` 未落盘/含 `error` 的假成功。
- **状态机目录名误判（`pipeline.py`）**：`collect_pipeline_status` 不再用输出目录名回退充当角色 slug（自定义目录名时不会把 `fetch`/`annotate`/`analyze` 产物误判为未完成）。
- **用户手写 `SKILL.md` 保护（`skill_writer.py`）**：
  - 修复 `force=False` 下带 UTF-8 BOM、CRLF 换行或无独占一行闭合 `---` 的残缺 frontmatter 误判触发整文件覆盖、清空用户手写前言/后记的问题；
  - 标记重复、只有 BEGIN 或 BEGIN/END 逆序时保留用户文件原样并返回 `kept_user_custom`（`changed: False` 与原因说明，提示可用 `--force`）；统一用 `read_text_utf8` 读取（剥 BOM、统一 LF）；
  - 新增 `_replace_frontmatter_description`：多行 YAML 折叠块（`description: >-` 等）整块替换为单行合规 `description`，不再残留孤儿续行导致 YAML 解析失败。
- **Persona 解析器边界与评分（`persona_validator.py`）**：
  - 支持完整 Markdown 代码围栏跟踪（`` ``` `` 与 `~~~`、可变长度围栏、围栏内不闭合标记不误闭合、反引号围栏 info string 含反引号不开启），围栏内的 `#` 注释与 `##` 示例标题不再污染 `sections` 或错误截断后续 Layer；
  - 三级子标题别名（`### 身份差异`、`### 边界感`、`### corrections` 等）不再串切到其他层，中文别名与 `correction` 识别限定 `level <= 2`，显式 `Layer N` 标题仍任意级识别；
  - `corrections` 逐条过滤占位词（`暂无`/`（暂无）`/`无`/`{...}`）与标题/引用行，单条正文含「暂无」二字不再清空整批真实纠错；兼容 `1、规则` 顿号后无空格列表；规则提取不再混入 `##` 标题行；
  - `--strict` 拒绝 `NaN`/`inf` 总分绕过 60 分门禁。
- **原声证据简报（`agent_brief.py`）**：`_clean_text` 不再把数值 `0` 吞成空字符串；`max_per_group=1` 时行为桶不再抽 2 条超上限；`max_per_group` 非整数回退安全值；NaN 置信度归零不参与比较；防串味红线改为通用约束并明确保留本角色真实共同历史（消除「巴别塔/特蕾西娅」示例误伤凯尔希等真实经历角色的问题）；自检命令补传 `--slug` 且对角色名内引号/换行做转义清理。
- **跨模块脏数据连环崩溃修复（`context: null` 根因与下游防御）**：
  - `speech_act_analyzer.py` 写回 `context.json` 时把非 dict 的 `context`（如 JSON `null`）规范化为 `{}`，不再因 `row.get("context") is not None` 放过而毒化下游 `relationship_graph.py`；同时加固 `classify_speech_acts`、`classify_with_context`、`detect_behavior_chains`（过滤非数值 confidence 防 `max()` 类型比较崩溃）、`detect_behavioral_patterns`、`detect_emotion_asymmetry`、`build_speech_act_profile`（修正先 `line.get("source")` 后 `isinstance` 的顺序错误）；
  - `relationship_graph.py` 全面加固 `_infer_line_relations`（含 `context` 非 dict 时 phase/interlocutor 提取）、`generate_contextual_relationships`、`merge_relationships`、`enrich_edges_with_strength`、`detect_relationship_evolution` 与 `compute_relation_trajectories`（过滤非字符串 phase key、非数值 strength）。
- **设定交叉验证与误区库（`canon_checker.py`）**：
  - 收敛 `_load_builtin_misconceptions` 与 `load_misconceptions` 的重复归一化逻辑为 `_normalize_misconception_item`：`check_patterns` 传单个字符串不再被逐字拆成正则字符；`exclude_patterns` 统一归一化为纯字符串列表（兼容字符串、`[{"pattern": "..."}]` 对象数组，修复单字符串逐字排除失效与 dict 传入 `re.search` 抛 TypeError 崩溃）；内置项同样做正则安全校验兜底；
  - 修复 `check_misconceptions` 中 `excluded` 标志跨匹配模式残留，导致前一模式被排除词豁免后后续独立违规模式被漏报的 bug；对非法正则与非 str 模式逐项容错跳过；
  - `cross_validate` 对 `sources` 去重排序后计算 `source_count`——同一来源重复写 2 次相同说法不再伪造 `source_count=2 / confirmed / high` 绕过单来源降级为 `unverified` 的保护；过滤非 dict 声明与 `field=None` 脏项。
- **口吻指纹与语料纯度（`dialogue_fingerprint.py`）**：
  - `prts-json` 输入无有效 `voice_lines` 时返回 `[]`（交由 CLI 报错退出），**不再回退把第三人称百科 `archives` 档案当作第一人称语音语料**污染角色口吻指纹；
  - `csv` 格式改用标准 `csv.reader` 解析，正确处理带引号含逗号文本（`"你好, 世界"` 保留逗号且不残留引号）与首行正文含 `label` 字样被误当表头跳过的问题；
  - 加固 `analyze_catchphrases`、`_collect_all_metrics`（`text: null` 或非字符串安全跳过）与 `compute_shifts`（维度为 `null` 或指标非数值时安全回退）。
- **Wikitext / Markdown / 剧情抽取（`game_data_parser.py`、`constants.py`、`story_extractor.py`）**：
  - `clean_wikitext` 的 HTML 标签清理收窄为合法标签名模式（`</?[a-zA-Z][a-zA-Z0-9]*...>`），不再把正文「攻击力 < 3000 且防御 > 100」这类数学比较式整段当 HTML 标签删掉；
  - 本地 Markdown 解析识别英文 `## Voice` / `## Voicelines` 小节（不再把整段语音漏入档案 archives），并过滤标准 Markdown 语音表格的表头行（`| 标签 | 文本 |` + `|---|---|`），不再把「标签/文本」当成真实台词；`clean_wikitext` 与 `extract_operator_data_from_wikitext` 兼容非字符串输入；
  - **修复 `SCRIPT_DIALOGUE_RE` 中 `[^"]+` 不匹配空说话人导致的死代码 bug**：改为 `[^"]*` 后，PRTS 最常见的空名旁白 `[name=""]...` 能真正进入原本写好的 `not raw_speaker` 旁白分支，归入下一条台词的 `narration`；
  - `_extract_script_dialogues` 旁白改为**按场景分桶**挂载：既不再把上一场景结尾旁白串入下一场景第一句台词，也保留新场景标题之后、第一句台词之前的开场旁白；`_extract_wikitext_dialogues` 先清理 Wikitext 再提旁白，内链 `[[恢复药剂(中)]]` 括号不再被误提为旁白；
  - `normalize_speaker_name` 移除全局 `_SPEAKER_ALIAS_MAP` 中跨时期代号硬映射（`魔王→特蕾西娅`、`维什戴尔→W`），非目标角色台词里提到「维什戴尔」不再被强行改成 `W`（目标角色自身的特定别名归一逻辑仍保留）。
- **语境标注（`context_annotator.py`）**：`annotate_voice_line` 对非字符串 `label`/`title`/`text` 安全处理（不再产生 `"None"` 文本或 `in` 判断 TypeError）；档案为 `None` 或空字符串时直接跳过（修前会把字符串 `"None"` 写入角色档案语料）；`build_context_json` 与 `_review_low_confidence_lines` 对非 list 语料、`context: null`、EOF/None 输入做完整容错。
- **时间切片与语义匹配（`temporal_slicer.py`、`semantic_matcher.py`）**：`compute_slice_metrics`、`compare_metrics`、`detect_emotion_arc`、`temporal_rule_eligibility` 全面防御 `None`/非有限数值输入；`_tokenize(None)` 安全返回 `[]`；`SemanticMatcher.search` 对非法 `top_k` 抛清晰 `ValueError`（保持 `top_k=0` 返回 `[]`、负数抛 `ValueError` 原契约），对后端返回的 NaN/非数值相似度安全归零排序。
- **基础设施（`shared_utils.py`）**：`validate_slug` 对非字符串抛 `ValueError` 并拒绝 Windows 保留设备名（`con`/`prn`/`aux`/`nul`/`com1-9`/`lpt1-9`，不区分大小写，短 slug 如 `w` 不受影响）；`split_sentences` 兼容 `None` 与非字符串；`atomic_write_text` / `atomic_write_json` 对孤立 UTF-16 代理项（lone surrogates）自动转义为字面 `\uXXXX` 落盘（修复落盘抛 `UnicodeEncodeError` 留下半截临时文件的问题）；`analyze_regex_safety` 与 `safe_compile_regex` 防御非字符串与空白正则输入。

### Changed
- **`pyproject.toml`**：`[tool.mypy]` 新增 `check_untyped_defs = true`，将静态类型检查扩展到函数体内部未标注类型的局部变量推导，本轮据此额外排查修复了十余处潜在类型收窄不一致问题。
- 依赖约束不变：核心运行时仍为**零第三方依赖**（`dependencies = []`），`requires-python = ">=3.10"` 不变，拼音 slug 使用内置 `_pinyin_chars.py` 纯 Python 映射（不依赖 `pypinyin`），`pypinyin` 仍为可选 extra。

### Added
- **`tests/test_audit_v391.py`**：新增 75 项纯离线、零可选依赖回归测试，覆盖上述全部修复点（并验证 `run_full` 非严格收尾 meta 同步、`speech_act_analyzer` CLI 对 `context: null` 的写回修复、`persona_validator --strict` 对 NaN 分数的拒绝等端到端行为）。

---

## [3.9.0] — 2026-12-23

架构收敛重构版本（主题：**「单主干 · 证据驱动」**）。在保持核心评分权重与零运行时依赖不变的前提下，
消除「根 SKILL.md 手敲命令清单」与 `pipeline.py` 两套执行大脑并存、Prompt 硬编码特蕾西娅示例导致跨角色串味、
Persona 模板与解析器契约脱节、生成物 `SKILL.md` 不像可挂载 Skill 等结构性病灶。共 735 项测试全绿。

### Added
- **证据简报编译器 `tools/agent_brief.py`**（纯本地计算、无时间戳、跨进程幂等）：
  - 自动汇总角色基础资料卡、`data_injector` 量化约束、上轮 `persona_validation.json` / `validation.json`
    的薄弱层与问题例句/冲突项，以及 `context.json` 中的时期时间线骨架；
  - **分层原声台词证据库**（4.1 按对话对象 / 4.2 按话语行为 / 4.3 按场景标签）：剔除 `source="archive"`
    档案叙述、过短/超长碎片与 `source="semantic"` 低置信标签；内部用行序号 `seq` 去重，**缺 `id` 的台词不会串号**，
    同一句跨桶最多出现 2 次，避免 AI 只看百分比凭空虚构 Layer 2「你会怎么说」；
  - 输出 `agent_brief.md`（含「0. 写作硬契约」与「6. 写完后的自检闭环」），支持 CLI `--stdout` / `--no-write` /
    `--max-per-group`（`<=0` 报退出码 2）。
- **流水线状态查询与结构化输出（`pipeline.py`）**：
  - 新增只读函数 `collect_pipeline_status(output_dir, slug="", name="")` 与 CLI `--status`（不要求 `--name`，
    支持 `--name` / `--slug` / `--output-dir` 定位目录；目录不存在退出码 1）；
  - 新增 CLI `--json`：stdout 最后一行输出单行 JSON 报告（含 `status`、`overall_status`、`delivery_status`、
    `missing_deliverables`、`validation`、`next_action` 与 `exit_code`）；
  - 新增智能 slug 沿用 `_align_implicit_slug()`：用户未显式传 `--slug` 且输出目录已有**同中文角色名**的 slug 时，
    自动沿用目录内 slug（解决第一次自定义 `--slug` 后、`--resume` 只传中文名被误判角色错配的问题）；
    显式传入 slug 或角色中文名不同仍严格拦截。
- **角色产物 `SKILL.md` 升级为「挂载即入戏」入口（`skill_writer.py`）**：
  - 标准 frontmatter 只含 `name` / `description`（JSON 转义），正文包含「你是 X」入戏指令、资料加载顺序、
    按作用域的冲突裁决优先级、自动提取自 `persona.md` 的 **Layer 0 / Layer 5 核心底线速览** 与对话防出戏红线；
  - 新增 `refresh_skill_md_from_artifacts(output_dir, slug, name, force=False)` 与 `BEGIN/END SKILL BODY` 标记：
    **标记外的用户手写段落原样保留**；无标记的自定义 `SKILL.md` 默认不覆盖（除非 `force=True`）；重复执行幂等；
  - `run_full()` 收尾统一刷新 `agent_brief.md` 与 `SKILL.md`：即使 `--resume` 因正文已齐跳过 `write` 步骤，
    AI 最新写入的 `persona.md` 核心规则依然会同步到 `SKILL.md`。
- **新架构测试套件 `tests/test_architecture_v390.py`**：26 个用例覆盖简报抽样与降级、Skill 增量同步、
  解析器容错、全离线两阶段人机交接闭环、状态机与退出码、Prompt/根 Skill 契约防腐，全部不依赖 PyYAML/pypinyin。
- **特蕾西娅预设数据独立归档 `docs/presets/theresa.md`**：仅当目标角色确为特蕾西娅时按需读取。

### Changed
- **执行主干归一（根 `SKILL.md` 全文重写）**：从 20KB 手敲 14 条子命令的平行手册，收敛为围绕 `pipeline.py`
  的薄编排 SOP（需求沟通 → 调 `pipeline.py` → 读 `agent_brief.md` 写正文 → `--resume --strict --json` 修订闭环）。
  根除文档中 `--output /tmp/operator_data_out.txt` 与读取 `/tmp/operator_data.json` 拼写不一致、
  `relationship_graph.py` 漏传 `--output`、以及 `/list-operators` 等不存在的伪斜杠命令；移除硬编码的 50 行特蕾西娅角色预设。
- **统一冲突裁决优先级表述**（根 `SKILL.md`、Prompt 模板、生成的 `SKILL.md` 与 `correction_handler.md` 统一口径）：
  按作用域判定——**Layer 0 与 Layer 5 本体底线最高不可破**；**Correction 对 Layer 1–4 细节与知识事实优先于对应层原文**
  （同小节越新越优先）；涉及 Layer 0/5 本体的修改须经用户确认后直接修改本体并在 Correction 记档；`knowledge.md` 提供背景事实辅助。
- **Prompt 模板契约对齐与去硬编码**：
  - `persona_builder.md` 重写为**单一完整闭合**的 ```markdown 模板（修复原 Layer 0 后提前闭合代码围栏导致 Layer 1–5
    裸露的问题）；Layer 2 开头固定「自称 / 口头禅 / 高频词」三字段行；删除 `{DATA_CONTEXT}` 手工复制占位段，
    改为优先读取 `agent_brief.md`；明确样例仅为格式演示、不得把他人特征写入当前角色；
  - `knowledge_builder.md`、`knowledge_analyzer.md`、`correction_handler.md` 清理「特蕾西娅专属」硬编码块与示例，
    误区防范统一指向 `canon_checker.py` 与 `tools/_data/misconceptions.json`（**单一事实来源**，内置 M001–M004 不变）。
- **`persona_validator.parse_persona` 重构为标题树解析**：支持 `## Layer N`、`### Layer N`、中文别名标题
  （如「核心性格」「身份」「表达风格」「禁忌与边界」）、同级或更高级标题下的 Layer 归属与子标题归属、遇到同级/更高级
  非 Layer 附录标题自动截断；Layer 1 支持散文段落回退提取；Layer 2 高频词支持顿号/中英文逗号/分号/空格/引号分隔；
  自动过滤 `{...}` 未替换占位符。对外返回的 7 个键保持不变，各层权重与 `overall_score` 算法未动。
- **样例角色 `SKILL.md` 更新**：`operators/w/SKILL.md` 用入戏模板重新生成；`operators/te-lei-xi-ya/SKILL.md`
  正文逐字保留，frontmatter 的非标准键 `version` / `user-invocable` 收进 `metadata` 字符串值并通过官方 `quick_validate.py`。

### Behavior Changes（升级前请知悉）
- **非严格模式 `full` 缺少 AI 正文时的退出码由 `1` 改为 `0`**：因为这是人机协作流程中「正常等待 AI 撰写正文」的交接态
  （`status="awaiting_draft"`、`meta.delivery_status="pending_ai_draft"`），不再是程序故障；`--strict` 下缺正文
  **仍返回 `1`**，未传 `--strict` 但希望把缺正文视为失败时也可使用 `--strict`。
  Python API `runner.run_full()` 的布尔返回语义保持不变（缺正文且未开 `allow_incomplete` 时返回 `False`）。
- **`meta.delivery_status` 补齐三态闭环**：`pending_ai_draft`（非严格缺正文交接）→ `skeleton_only`（显式
  `--allow-incomplete` 骨架交付）→ 正文补齐校验通过后自动更新为 `ready` 并移除 `missing_deliverables`。
  `collect_pipeline_status` 的 `overall_status` 也会识别 `skeleton_only` 保持一致。
- **只读 `--status` 查询不刷 slug 不一致告警**：仅当显式传 `--slug` 时才覆盖目录 slug；只给 `--name` 时优先读取目录
  `meta.json` / `context.json` 中已落盘的 slug，避免自定义 slug 角色查询时产生「--resume 重跑 fetch」误报日志。

### Unchanged（刻意保持稳定的契约）
- Layer 0–5 权重（0.35/0.10/0.20/0.10/0.05/0.20）、扩展融合方式与 `overall_score` 算法；
- `misconceptions.json` 内置 4 条误区（M001–M004）与 `tools/_data/`（7 项）/ `tools/_prompts/`（7 项）资产文件名清单；
- `STEP_ARTIFACTS` 与 `--resume` 跳过判据（`validate` 永不跳过；`write` 需四个非空文件）；
- `load_sources` / `load_text` 等公开 API 语义、`version_manager` 快照清单与回滚返回值语义、
  零第三方运行时依赖与内置拼音表确定性 `to_slug`。

### 验证基线（2026-12-23 实测）
- `pytest tests/`：安装与未安装 `pypinyin`/`PyYAML`/`jsonschema` 两种环境均为 **735 passed, 2 subtests passed**；
- 分支覆盖率：语句 **76.09%**（6195/8142）、分支 **65.46%**（2562/3914）、综合 **72.64%**（CI 门禁 `>=66%`），
  新模块 `agent_brief.py` 综合覆盖率 **89.46%**；
- `ruff check tools/ tests/ .github/scripts`、`ruff format --check`（51 个文件）、`mypy tools/`（24 个源文件）全部 0 错误。

---
## [3.8.2] — 2026-12-23

两轮全量代码审查与修复汇总发布版本：第一轮修复 22 个生产/数据/测试文件中的缺陷，第二轮解除原报告列出的
全部 7 项「刻意保留的设计边界」，并补充发现并修复了一批数据与计分实锤 bug。
生产代码 `tools/` 保持**零第三方运行时依赖**（`pypinyin` 仍为可选 extra，核心功能不再依赖它是否安装）。

### Added
- **`pipeline.py` 新增 `--allow-incomplete` / `PipelineConfig.allow_incomplete`**：默认完整流水线（`full`）在
  `knowledge.md` / `persona.md` 尚未由 AI 生成时明确返回未完成（非 0 退出码），打印下一步生成指引并把
  `meta.json` 标记为 `delivery_status: "pending_ai_draft"`；显式传 `--allow-incomplete` 才允许仅以骨架结束。
- **`tools/_pinyin_chars.py`（新增内置数据模块）**：固化 GB2312 全量 6763 个汉字的无声调拼音表与常见多音词组映射，
  随 wheel/sdist 自动分发，运行时纯标准库解析。
- **回归测试**：新增 `tests/test_audit_fixes_v382.py`（20 项）与 `tests/test_audit_fixes_v382_round2.py`（18 项），
  并扩充 `test_regression_v360.py` / `test_regression_v362.py`（各净增 1 项），全量测试由原 669 项提升至 **709 项**。

### Changed
- **`LAYER_WEIGHTS` 与 `overall_score` 综合评分**：六层核心权重保持原比例，新增 `style_consistency`（0.15）与
  `relationship_tone`（0.05）两个独立量化维度；仅在对应产物存在且检查未跳过时并入全局 `overall_score`，
  按实际可用层权重自动归一化（扩展产物缺失时六层结果与原算法一致）。`_layer_has_testable_rules` 统一识别
  `skipped=True`。
- **`canon_checker.load_sources`**：默认遇到缺失或非普通文件直接抛出 `FileNotFoundError`，不再静默丢弃来源继续出报告；
  确需容错时显式传 `skip_missing=True`。CLI 预检仍输出中文提示并以退出码 2 结束。
- **`to_slug` 拼音 slug 完全确定性**：运行时不再导入 `pypinyin`，改为「完整词组表精确匹配 → 词组最长匹配 + 内置汉字表转写
  （含多音词组修正）→ NFKD 拉丁字母规范化 / 生僻文字码位 token → 纯符号 sha1 兜底」，装/未装 `pypinyin` 结果逐字节一致。
- **根 `SKILL.md` frontmatter 符合官方 Skill 规范**：非标准顶层键 `version` / `argument-hint` / `user-invocable` 收进
  `metadata`（值均为字符串），版本更新为 `"3.8.2"`，通过官方 `quick_validate.py` 校验。
- **版本号**：`pyproject.toml`、`SKILL.md` metadata、`README.md`、`README_EN.md`、`AGENTS.md` 同步升至 `3.8.2`。

### Fixed
- **话语行为内建 fallback 规则漏两类（7 种 → 9 种）**：`_SPEECH_ACT_RULES_BUILTIN` 补齐 `directive`（命令/指令，2 条）与
  `threat`（威胁/挑衅，3 条）规则，与 `speech_act_rules.json` 及 `ACT_TYPE_LABELS` 的 9 种类型对齐；资产 JSON 缺失时不再漏标。
  `SKILL.md` 文案同步更正为 9 种。
- **关系名库与别名错配**（`operator_db.json` 与内建名库同步修正）：
  - `迷迭香` 的 `en` 由错误的 `"Rosa"` 改为 `"Rosmontis"`，`race` 由 `"斐迪亚"` 改为 `"菲林"`；
  - `"Rosa"` 别名原错指 `迷迭香`，修正指向 `早露`（Роса 拉丁转写），并补 `Poca` / `Роса` / `Rosmontis` 别名与 `早露` 正名；
  - `W` 的 `en` 由异格代号 `"Wiš'adel"` 改为 `"W"`，`"Wiš'adel"` 别名与 `维什戴尔` 保持一致；
  - `operators` 中英文键 `"Logos"` 规范为中文正名 `"逻各斯"`，`aliases["Logos"]` 指向 `"逻各斯"`。
- **关系实体抽取与归一化缺陷**：
  - `兄长` / `小兔子` / `老女人` / `魔王` 等泛化称谓不再参与正文子串自动抽取（避免「她的兄长」误抽为特雷西斯），
    保留 `normalize_name` 显式查询能力；
  - `normalize_name` 增加非字符串/空串防御、别名大小写不敏感查找与链式跟随环检测（防死循环）；
  - Aho-Corasick 自动机缓存键纳入别名目标值（修复同键不同值串缓存），并增加缓存容量上限；
  - `relationship_graph.json` 报告内嵌完整 `annotated_relations`（自包含产物），`data_injector` 的 `relationships`
    段优先消费它并回退 `context.json`；
  - 传统模式 `--input` 缺失文件与显式 `--operator-db` 路径错误统一走 `cli.require_input_file`（中文报错 + 退出码 2，无裸 traceback）。
- **Persona 计分失真修复**：
  - `validate_layer5_taboos`：同一禁忌的多个关键词在同一条台词命中只计一次违规，计分改为与 Layer 0/1/3/4 一致的
    规则通过率口径（不再按命中次数扣 10 分导致一句话扣穿到 0）；
  - `validate_layer2_style`：口头禅/高频词未出现记为中性 `not_observed`（不再因「这段没说口头禅」扣分），高频词按频次/行占比
    评估；无有效计分项时 `score=None` 而非 0 分；
  - `validate_style_consistency` / `validate_relationship_tone` 跳过或无可计分指标时返回 `score=None` + `skipped=True` /
    `testable_checks=0`，不再虚报 100 分进入总分。
- **流水线断点续传误判**：`STEP_ARTIFACTS["write"]` 增加 `knowledge.md` 与 `persona.md`（非空），`--resume` 不再把
  仅有骨架的目录判为 write 已完成。
- **Prompt 文案**：`tools/_prompts/persona_builder.md` 示例中的旧别名 `console` 更正为规范名 `comfort`。
- **第一轮修复要点（随 3.8.2 一并发布）**：统一行 ID 为 `V000` 起的字符串、第 8 章归属 `chernobog`、第 9 章 `resurrected`、
  `BB-` 活动映射 `babel`、`context.schema.json` 的 `timeline` 与行 ID 对齐代码实际输出、`--strict` 严格拦截低分与缺失校验报告、
  `data_injector` / `skill_writer` / `version_manager` / `phase_inferrer` / `temporal_slicer` 等模块的边界与并发/原子写修复。

---

### 3.8.2 过程记录 · 第二轮逐文件审查明细
第一轮修完 8 个缺陷后，对 22 个工具模块逐一做了第二轮审查（边界条件 / 异常处理 /
资源释放 / 性能 / 重复代码 / 设计逻辑）。本轮确认并修复 11 处，不引入无关重构。

#### Fixed — 异常处理
- **必需输入不可用时抛裸 traceback（P1，6 个工具）**：`speech_act_analyzer` /
  `dialogue_fingerprint` / `relationship_graph` / `temporal_slicer` /
  `persona_validator` / `phase_inferrer` 的 `main()` 直接
  `json.loads(read_text_utf8(path))`，路径写错或文件损坏时把
  `FileNotFoundError` / `JSONDecodeError` 的整段 traceback 抛给用户，且退出码是 1
  （运行期失败）而非 `tools/cli.py` 规定的 2（用法/前置错误）。新增
  `shared_utils.InputFileError` + `load_json_required()` 与
  `cli.load_input_json()` / `cli.require_input_file()` / `cli.fail_usage()`，
  统一收敛为「一条可读错误 + 退出码 2 + 无 traceback」。
- **`game_data_parser --source local` 缺文件（P2）**：抛裸 `FileNotFoundError`，
  改为 `cli.require_input_file()`。
- **`context_annotator.load_timeline` 降级不完整（P1）**：只捕获 `FileNotFoundError`，
  路径不在白名单（`ValueError`）或文件不可读/是目录（`OSError`）会让整个 annotate
  步骤在做完昂贵工作后崩掉——而 knowledge.md 按设计是**可选**输入。改为对
  `ValueError` / `OSError` 一律告警并返回空时间线。
- **`skill_writer.delete_skill --force` 失败无报告（P2）**：`shutil.rmtree` 中途失败
  （Windows 文件占用 / 只读）时目录已**部分删除**，旧实现只抛 traceback。改为返回
  结构化 `{"success": false, "partial": true, "remaining": [...]}` + 人工确认提示。
- **`version_manager.rollback_version` 中途失败无报告（P2）**：逐个 `copy2` 中途失败
  会让当前目录落在「新旧混血」状态而 `meta.json` 未更新。改为返回
  `{"success": false, "partial": true, "copied": [...]}` 说明已覆盖哪些文件。

#### Fixed — 数据完整性
- **`data_injector --output` 把错误文案写进输出文件（P1）**：角色目录不存在时
  `generate_data_context` 返回一句「错误：角色目录 … 不存在」的**文本**，旧实现照样
  写进 `--output` 并打印「已写入」——下游生成 persona/knowledge 的 Agent 会把错误
  文案当成有效数据上下文读进去。改为先判定、前置错误时不落盘任何文件。
  `generate_data_context()` 的返回值语义保持不变（外部调用方可能依赖）。

#### Fixed — 状态与并发
- **`pipeline` 模块级模式/超时被后建的 runner 覆盖（P1）**：`_current_mode` /
  `_current_timeout` 是模块级全局量，任何 `PipelineRunner.__init__` 都会覆盖它。
  实测：先建 function 模式的 A、再建 subprocess 模式的 B，A 之后会按 subprocess
  执行，且各自 `tool_timeout` 互相串味。新增 `PipelineRunner._run_tool()`，在
  `_mode_lock` 保护下临时切换全局量、调用后恢复；`run_tool` 的公开签名
  （4 参数、`interactive` 关键字）保持不变，既有 monkeypatch 与外部调用方不受影响。

#### Fixed — 契约一致性
- **用法错误退出码 1 → 2（P2，5 处）**：`dialogue_fingerprint`（互斥 / 未指定模式）、
  `relationship_graph`（同）、`persona_validator`（未指定模式）用 `sys.exit(1)`，
  违反 `tools/cli.py`「用法错误 → 2，一律走 `finish()`」的规定。统一改为
  `cli.fail_usage()`。

#### Fixed — 逻辑一致性 / 死代码
- **`canon_checker` 两条路径否定词表不一致（P2）**：`check_misconceptions`（8 项）与
  `check_generic_misconceptions`（6 项）做的是同一件事——「匹配点附近在纠正误解就
  不报警」——却各维护一份词表。含「不等于」的文本能抑制角色误解告警却抑制不了通用
  模式告警。统一为模块级 `_NEGATION_CUES` + `_is_negation_context()`（取较完整的
  8 项，通用路径因此多抑制 2 个否定词——这是**有意的行为变化**，方向与两条路径的
  既定语义一致）。
- **`canon_checker.check_character_consistency` 空操作（P3）**：移除无效果的
  `taboo.lower()`（返回值被丢弃，读起来像在做大小写归一化）。
- **`dialogue_fingerprint.analyze_catchphrases` 死变量（P3）**：移除从未使用的
  `total_chars` 累加。

#### Added
- `tests/test_audit_fixes_round2.py`（51 个用例）：逐个锁定本轮修复。

#### Verified
- 测试 617 → **668 passed**（2 subtests），行/分支覆盖率 **71.14%**（门禁 66%）。
- `ruff check` / `ruff format --check` / `mypy tools/` 全绿（0 error）。
- `python -m build` + `twine check` + `check_packaged_assets.py` 全过；
  wheel 干净安装后 `data_dir()` / 误解库 / 新 CLI 助手均可正常导入。
- 两个随包角色（`w` / `te-lei-xi-ya`）的 analyze / validate / write / inject
  全链路 exit 0；`--mode function`、`--resume`、`--dry-run` 均正常。

---


### 3.8.2 过程记录 · 第一轮全量审查明细
一次全量审查（结构 / 逻辑 / 构建 / 错误处理 / 安全 / 性能 / 测试 / 文档）确认并修复了
8 个缺陷。不引入无关改动，接口与行为尽量保持不变；除下述修复外无行为变化。

#### Fixed
- **活动信息模板解析越界（P0，`prts_client.fetch_activity_info`）**：起始行的 `{{` 被
  计入两次，`depth` 从 2 起步，闭合行只减到 1，模板**永不闭合**——解析器会一路读到
  页面末尾，把后续模板的字段当成活动信息写入（实测 `名称` 被后面的模板覆盖）。
  改为「模板外才识别起始行 + 起始行只计一次 + 先收集字段再判闭合」，并让字段切分
  按顶层 `|` 进行（嵌套模板内部的 `|` 不再拆字段）。- **目标角色台词被静默丢弃（P0，`story_extractor`）**：`normalize_speaker_name` 已实现
  且有测试，却**从未接入提取链路**。`特蕾西娅(幼年)` / `魔王` 这类带括号注释或别名的
  说话人一律 `is_target=False`，整条台词不进语料。现已在脚本格式与 wikitext 格式两条
  提取路径都接线。
- **内部字段泄漏进 `context.json`（P1，`context_annotator.main`）**：只 pop 了
  `_inference_source` / `_inference_confidence`，漏掉 `_inference_scope`。随包两个档案
  共 84 行受影响。已补齐，并清理了两个随包产物。
- **`dialogue_fingerprint` 缺少资产自检（P1）**：它读 `emotion_lexicon.json` 却不像
  其余 4 个消费资产的工具那样调 `cli.require_assets()`，安装态资产缺失时静默退回内建
  词典——同一份语料在仓库态与安装态会得到两套指纹。现已补上，缺失时以退出码 2 失败。
- **运行时资产清单与打包清单漂移（P1，`assets.REQUIRED_DATA_FILES`）**：3.8.0 新增
  `speech_act_prototypes.json` 时只更新了打包清单与文档，运行时自检漏检，wheel 少打
  该文件时 `--semantic` 静默降级。清单补齐到 7 项，并新增测试断言两份清单不再漂移。
- **关系图谱 `top_relations` 置信度排序反了（P2，`relationship_graph`）**：用置信度
  字符串直接参与排序，字典序得出 `low > medium > high`。改为按显式权重表排序。
- **两套互相矛盾的 slug 校验（P2）**：`constants.SLUG_RE` 放行的 `w-` / `a--b` 会被
  `shared_utils._SLUG_FORMAT_RE` 判成非法——pipeline 认可的 slug 刚写进 `context.json`
  就被自己的 schema 校验报错。schema 侧改为复用 `SLUG_RE` 这一唯一真源（未收紧
  `validate_slug`，因此路径遍历防护与既有行为均不变）。
- **`version_manager` 违反 CLI 退出码契约（P2）**：用法错误走 `sys.exit(1)`，而
  `tools/cli.py` 规定用法错误应为 2 且一律走 `finish()`。改为结构化 JSON + `cli.finish()`。

#### Changed
- `tests/test_audit_fixes.py`（43 个用例）：为上述每个缺陷补回归测试。
- `docs/ARTIFACTS.md`：资产校验描述由已废弃的「数量断言（6 JSON + 7 md）」改为
  「逐项点名断言（7 JSON + 7 md）」，并补上运行时自检清单的一致性要求。
- `tools/pipeline.py`：修正 `step_fetch` 中与实际行为不符的「跳过 slug 验证」注释。

---

## [3.8.1] — 2026-12-16

主题：**修掉 3.8.0 发布后让两条 CI 同时红掉的打包断言**。
发出去十几分钟，`CI / Package` 与 `Release / Build sdist + wheel` 同时在
「Assert packaged assets」这一步失败。原因不是包缺东西——wheel 和 sdist 里 7 个
`_data/*.json`、7 个 `_prompts/*.md` 一个不少——而是两处 workflow 都写着
`len(data) == 6`，而 3.8.0 新增了 `speech_act_prototypes.json`。

计数式断言的毛病是**把「新增资产」和「资产丢失」判成同一种失败**，且报错只给总数
（`_data=7/6`）不给文件名，排查得回去数文件。

### Fixed
- **打包资产校验改为「逐项点名」**：新增 `.github/scripts/check_packaged_assets.py`，
  `REQUIRED_DATA` 7 项、`REQUIRED_PROMPTS` 7 项逐个校验，缺哪个报哪个；
  清单外多出的文件只打印提示、不影响结论。`ci.yml` 的 wheel/sdist 两步与
  `release.yml` 的 `Assert packaged assets` 全部改为调用该脚本，清单只维护一份。
- **sdist 断言不再依赖总数**：原 `assert len(data) == 6` 换成「必需项齐全」，
  sdist 走 `MANIFEST.in` 的 `recursive-include`，将来加资产不会假红。

### Added
- **`tests/test_packaging.py`**（10 个用例）：断言打包清单与 `tools/_data`、
  `tools/_prompts` 的实际内容**完全相等**（清单漂移会在本地 `pytest` 先红，
  不必等 CI 跑完）；断言每个 `_data/*.json` 都被某个 `tools/*.py` 引用
  （防「打进包但没人读」的孤儿资产）；断言 `pyproject` 的 `package-data`
  与 `MANIFEST.in` 仍覆盖两个目录；并用临时 wheel 验证校验脚本对
  「缺项」报错、对「多出项」放行、对 dist 为空返回 1。
- `ruff` 检查范围纳入 `.github/scripts`（`ci.yml` 的 lint 与 format 两步）。

### Changed
- 测试数 564 → **574**；`docs/ARTIFACTS.md` 的 `tools/_data/` 清单补
  `speech_act_prototypes`（6 → 7 个 JSON）；`MANIFEST.in` 注释同步并指向清单真源。

### Notes
- **3.8.0 的包本身是好的**，坏的只是校验脚本；`v3.8.0` 的 tag 与 release 不动，
  3.8.1 只修 CI 与测试，无运行时行为变化。
- 这类「新增资产 → CI 假红」的根因是阈值写在两个地方，所以这次不满足于把 6 改成 7。

---

## [3.8.0] — 2026-12-16

主题：**把「角色主时期」从猜词改成档案时间线，并为每个时期结论标注粒度**。
3.7.1 修掉了会静默出错的口子，但复查仍发现四类结构性问题：时期靠词表逐句猜（W 的 38 条语音里
强标记命中数为 0，只能全判 `low` 或退回默认值）、`infer_phase_ensemble` 接了生产但强标记会被
"语料归属 + 默认值"的合计权重压掉、`semantic_matcher` 是死代码、`--interactive` 只覆盖 `low/unknown`
而真正该复核的「语料级归属」行（标 `medium`）完全进不来。

### Added
- **角色级时期档案 `PhaseProfile`**（`phase_inferrer.py`）：`infer_phase_profile()` 从干员档案抽出
  「现时锚点 → 阵营 → 履历起源期 → 默认值」四级判定，输出 `primary_phase` / `candidates`（履历时间线）/
  `confidence` / `source` / `scope`。W 判为 `rhodes`（「与罗德岛达成合作共识，并持续至今」），
  履历完整保留 `babel→integration→chernobog→resurrected→rhodes`；特蕾西娅判为 `babel`。
- **`extract_phase_timeline()`**：按叙事顺序抽时期序列，同一句内按 `PHASE_ORDER` 排序，
  解决「跨三个时期被压成一个时期」的问题。
- **`phase_scope` 粒度字段**（行级）：`line`（这句有证据）/ `corpus`（整个角色处在此时期）/
  `prior`（只有默认值）。`context.json` 顶层新增 `phase_profile`，`stats` 新增
  `phase_scope_distribution`；`temporal_slicer` 只接受 `phase_scope == "line"` 的行，
  并输出 `scope_distribution` 与 `note`。
- **`--semantic` 开关**（`speech_act_analyzer.py`，默认关闭）：原型句相似度兜底，
  阈值 `0.40`，置信度上限 `0.5`，标签 `source="semantic"`。按实测精度决定默认关闭——
  开启后 W 多出 7 条标签，但「你会感染的」会被判成宽慰，混进生产数据反而降低可信度。
- **`--interactive` 接入 pipeline**：`pipeline.py` 新增同名开关，stdin/stdout 直通，
  并在提示里带 `[idx/total]` 进度。
- **`tests/test_v380.py`**（96 个用例）：时期档案四条判定路径、时间线抽取、scope 分级、
  语义兜底阈值与"不进画像"、切片顺序退化、CLI 退出码、PRTS 重试策略、解析器嵌套模板、
  行为链/情绪不对称/行为规则、人工复核覆盖面。

### Fixed
- **强标记被先验压掉（P0，`phase_inferrer.infer_phase_ensemble`）**：W 的「特蕾西娅」是 2.5 的强标记，
  却输给「档案时间线 2.0 + 默认时期 1.5 = 3.5」，一条明确提到巴别塔时期的台词被判成 `rhodes`。
  现在权重不跨层相加：行内证据 ≥2.0 时只在行内选赢家，先验仅作兜底。
- **跨时期台词冒充铁证（P1）**：一句台词同时命中两个时期的强标记（「在切尔诺伯格，赦罪师带走了她」）
  时取时序靠前者但降为 `low`，`source` 写「时期冲突」，不再给 `medium`。
- **归档阵营被当成履历起源（P1，`infer_phase_profile`）**：`faction=罗德岛` 会先进 `candidates`，
  再被「无现时锚点 → 取起源期」选中，把已故角色判成 `rhodes`。现在归档归属不写入履历。
- **他人旁白误当现时锚点（P1）**：特蕾西娅档案里「可是时至今日，罗德岛已经不可能再完全置身事外」
  是凯尔希的评述。`_current_phase_from_texts` 要求句子必须提到角色名才采信。
- **切片退化时文案自相矛盾（P2，`temporal_slicer.detect_emotion_arc`）**：`context.json` 自 3.8.0 起
  不再写 `timeline`，`ordered_phases` 恒为空，于是 1 个切片也输出「仅有 0 个时期」。新增
  `_order_phases()`，timeline 缺失时按 `PHASE_ORDER` 排序。
- **`analyze_regex_safety` 误报（P2，`shared_utils._REDOS_DANGEROUS`）**：删掉「捕获组内量词 + 组外量词」
  与「多个 `\d` 量词」两条文本规则——它们把 `(\d+\.\d+)+`、`\d{4}-\d{2}-\d{2}` 判成危险。
  两种结构是否有风险取决于组内有无分隔符，AST 的 `_is_pure_quantifier_chain` 已能区分。
- **样例数据污染（P1，`operators/`）**：`w/operator_data.json` 的 V009 是 `{{DrName` 截断残留、
  特蕾西娅样例的 `source_url` 是 `%!E(MISSING)` 二次格式化残留、V035 有模板残留。
  两者都用新解析器从 PRTS 重抓（W 38 条 / 魔王 38 条，模板残留 0），并重生成全部产物。
- **话语行为规则覆盖（`speech_act_rules.json`）**：补 2 条威胁规则（数到三 / 最后通牒 / 投降的机会），
  W 的「我数到三，你们还有投降的机会」不再只能靠语义兜底。

### Changed
- **`PHASE_ORDER` 改为剧情时序**：`early→babel→integration→chernobog→resurrected→rhodes`。
  **这是 breaking change**：旧序把整合运动/切尔诺伯格排在巴别塔之前，会让
  `compute_relation_trajectories` 判反关系方向（"关系变好"判成"变差"）。重跑即修正。
- `CHAPTER_PHASE_MAP`：0–3 章→`chernobog`、4–6 章→`integration`、7 章→`chernobog`、8–9 章→`babel`（原 0–7 一律 `early`）。
- `FACTION_CATEGORY_PHASE` 删除拉特兰/莱塔尼亚/乌萨斯/炎国/汐斯塔等**地区**映射（出身地不是时期），罗德岛改指 `rhodes`。
- `OPERATOR_DEFAULT_PHASE["W"]` 由 `babel` 改为 `rhodes`（默认值取「现时」，babel 由履历时间线表达）。
- **`context.schema.json` 升 1.1.0**：新增行级 `phase_scope`、顶层 `phase_profile`、`stats` 四个分布字段。
- 版本 3.8.0；测试 **564 passed**，行覆盖率 **70.19%**（4376/5971）、分支 **63.64%**（1801/2830），
  CI 门禁 `--cov-fail-under` 由 58 提到 66。

### Known limitations
- 时期仍不是剧情时间线：没有强标记、档案也没有现时锚点的台词只能记 `corpus`/`prior`，
  这是如实标注而非缺陷；`confidence=low` 的档案结论要用 `candidates` 读，不要只读 `primary_phase`。
- `semantic_matcher` 已接入 `speech_act_analyzer`（`--semantic`），但仍未进 `dialogue_fingerprint`。
- 话语行为标签覆盖率：W 的 46 条非档案行中 24 条有规则标签（52%），其余需人工或语义兜底。
- GitHub Social Preview 没有公开 API，仓库首页缩略图只能手动上传 `docs/assets/social-preview.png`。

---

## [3.7.1] — 2026-12-16

主题：**堵住会静默产出错误档案的两个口子**。3.7.0 把阶段推断的口径修对了，但复查发现
「解析台词」和「复用输出目录」两处会悄悄把 A 的数据写成 B 的档案，且阶段置信度仍会被先验凑高。

### Fixed
- **语音台词被模板截断（P0，`game_data_parser.py`）**：`{{VoiceData/word|中文|{{DrName|前缀=Dr.}}，…}}`
  这类嵌套模板，旧实现用非贪婪正则，会在内层 `}}` 处收尾，把整句变成 `{{DrName|前缀=Dr.`。
  改为括号配对扫描 `_find_template_close` / `_split_template_args`，并按层级渲染模板：
  `{{DrName}}` 还原为「博士」，其它模板取最后一个可见参数。`clean_wikitext` 同步支持嵌套与 `{{color|…}}`。
- **`--resume` 跨角色错配（P0，`pipeline.py`）**：`_step_completed` 只看文件是否存在，
  在已有 W 产物的目录里跑「特蕾西娅」会跳过 fetch/annotate，最终 `meta.name=特蕾西娅`
  而 `context.character=W`，并返回成功。现在 annotate 前校验 `operator_data.slug`，
  `_step_completed` 校验 `context.json` 的 slug，`step_write` 以 `context.character` 为准；错配直接失败（exit 1）。
- **先验抬高置信度（P1，`phase_inferrer.py`）**：置信度用了含先验的加权票，
  「关键词 2.0 + 干员默认 1.5 = 3.5」被判 `high`。改为只统计行内证据；2.5 档（强标记）
  还需至少两个独立来源印证才记 `high`。
- **强标记与关键词双计（P1）**：同一个词（如「巴别塔」）同时命中强标记 2.5 与内容关键词 2.0，
  单条短句就能到 4.5。现在同词同 phase 只计一次。
- **离线不消费 operator_data（P1，`context_annotator.py`）**：`_get_default_phase` 收了
  `operator_data` 却不用，离线时阵营信息被忽略、且仍会联网查分类。新增
  `infer_phase_from_faction`，本地阵营优先于联网，`--skip-fetch` 下不再发请求。
- **离线网络开销（P1，`prts_client.py`）**：`fetch_page_categories` 原先无缓存、按 30s×5 次重试。
  现在加进程内缓存（失败也缓存）、12s 超时，并支持 `ARKNIGHTS_OFFLINE=1` 短路；`--skip-fetch` 自动开启。
- **`canon_checker` 统计不闭合（P1）**：`total_claims` 是原始声明数，按字段合并后与
  `confirmed+conflicted+unverified` 不相等（实测 4 vs 2）。新增 `validated_claims` 明确口径；
  未知来源的可信度从 `medium` 改为 `unknown`，不再让无出处断言看起来已验证。
- **`data_injector` 畸形产物崩溃（P1）**：`relations: null`、`slices: 3`、`delta: null`
  会抛 `TypeError` / `AttributeError`。新增 `_as_list` / `_as_dict` / `_fmt_num` 守卫，五个格式化函数对畸形输入只降级不崩。
- **回滚遗留文件（P1，`version_manager.py`）**：回滚到旧版本时，新版本新增的 `knowledge.md`
  等文件会残留在当前目录，形成混合档案。现在返回 `stale_files` 并在 `note` 中提示人工确认。
- **话语行为规则覆盖不足（P2，`speech_act_rules.json`）**：新增疑问兜底、命令、威胁共 5 条规则，
  并补 `directive` / `threat` 两个类型（含中文标签）。W 的 47 行中带标签行从 10 行增至 17 行。
- **schema 与实现不符（P2）**：`context.schema.json` 把 `speech_acts` 声明为字符串数组
  （实际是对象数组），且缺 `phase_source` / `phase_confidence`；`validate_context` 同步校验这两项。
- **样例数据自相矛盾（P2）**：`operators/te-lei-xi-ya/context.json` 的 `stats.total_lines=38`
  而实际只有 20 行，重算为 20；`tests/COVERAGE.md` 的 CI 门禁仍写 44，改为 58。

### Changed
- 版本 3.7.1；测试 **465 passed**（原 410），综合覆盖率 **65.42%**（行 68.56% / 分支 58.81%，原 63.22%）。
- `rate_limited_urlopen` 标注 deprecated（仓库内已无调用方，保留兼容外部脚本）。

### Known limitations
- 阶段推断仍是词表启发式，不是剧情时间线；没有强标记的台词只能记 `low`（这是如实标注，不是缺陷）。
- `semantic_matcher` 未接入主流水线。
- `operators/` 下两个样例仍是 v3.6.x 产物，阶段字段与现行逻辑不一致（已在 README 注明）。

---

## [3.7.0] — 2026-12-16

主题：**不再把「猜出来的时期」当成「读出来的时期」**。上一版能跑通全链路，但阶段标签与它的置信度
没有进入下游决策：W 的 38 条语音被整体压成 `early`，时序工具照样拿它和 8 条 `babel` 台词做差分。
本版把证据分层、把置信度写进产物、让下游拒绝不合格的切片。

### Changed
- **时期标记分层**（`constants.py`）：`PHASE_STRONG_MARKERS` 只收时期专有名词
  （early: 切尔诺伯格/塔露拉/整合运动；babel: 巴别塔/特蕾西娅/特雷西斯/王旗/摄政王/和平协议/卡兹戴尔内战；
  resurrected: 伦蒂尼姆/飞空艇/黑冠/赦罪师/飞地），`PHASE_WEAK_MARKERS` 收全时期通用词
  （佣兵、矿石病、天灾、撤退、行动…）。`CLUSTER_KEYWORDS` 保留为两者并集，旧下游不受影响。
- **语料级聚类不再冒充行级结论**（`phase_inferrer`）：`infer_phase_from_content_cluster` 改为强标记 ×2、
  弱标记 ×1，且**至少命中一个强标记**才给结论；只有通用词时返回 `None`。
  `infer_phase_from_operator_categories` 对无阵营干员返回 `unknown`，不再硬编码 `early`。
- **`infer_phase_ensemble` 接入生产**：新增 `operator_default`（先验，权重 1.5）与 `strong_marker`（证据，权重 2.5）两层；
  旧版 `operator_category` 只定义权重从未投票。先验来源不计入「证据权重」，行内证据为 0 时置信度一律 `low`
  （"这是归属，不是证据"）；证据权重 ≥3 且占比 ≥0.5 记 `high`，≥2 记 `medium`。
- **产物新增字段**：每行 `context.phase_source` / `context.phase_confidence`；`stats` 新增
  `phase_confidence_distribution`、`phase_source_distribution`、`phase_low_confidence_ratio`。
  剧情行若元数据带时期，置信度记 `high`（`剧情元数据(story_extractor)`），缺失时走同一套 ensemble。

### Fixed
- **W 的阶段结论**：`phase_distribution` 由 `{'early': 38}`（伪行级分期）变为 `{'babel': 38}`，
  且 `phase_confidence_distribution={'low': 38}`、`phase_low_confidence_ratio=1.0`——
  如实标注「归属到干员默认时期」，而不是给每条台词编一个时期。
- **时序伪对比**（`temporal_slicer`）：新增 `temporal_rule_eligibility` 与 `MAX_LOW_CONFIDENCE_RATIO=0.5`；
  参与对比的切片低置信占比过半即跳过，`rules_skipped` 写明原因。W 从「5 条早期↔复活的规则」
  变为「0 条 + 原因」：单切片且 `低置信时期占比 100% > 50%`。
- **`--interactive` 覆盖面**：改为按 `phase_confidence` 筛 `low`/`unknown`，语音行与剧情行都包含；
  支持输入中文时期名；复核后重建 `inference_results`，`inference_report` 不会仍报旧计数。
- **`relationship_graph.json`** 新增 `summary`（边数、按类型分布、推断边数、时期/轨迹计数、最强 5 条关系），
  供只读结论的消费者使用；完整边仍在 `context.json.annotated_relations`。
- **`analyze_regex_safety`**：识别「量词修饰的重叠选择支」——`(?:a|aa)+$`、`(a|a)+`、`^(\w|\w\d)+$`
  现在判危；同时收紧误报，`(ab)+`、`(a|b)+`、`(?:ab|cd)+` 不再被判为灾难性回溯。
- **`canon_checker.cross_validate`**：手工构造或旧版声明缺 `field_label` 时不再 `KeyError`，
  回退到 `CANON_FIELDS` 的标签。

### Tooling
- `pyproject.toml`：`warn_redundant_casts` 从 per-module overrides 移到全局，消除 3 条配置警告；
  mypy 22 个文件 0 错误。
- CI：`lint` job 增加 `ruff format --check tools/ tests/`；覆盖率门禁 `--cov-fail-under` 由 44 提到 **58**。
- 全仓 `ruff format`（26 个文件重排），补 `E501` 长行。

### Tests
- **410 passed**（v3.6.3 为 356）：新增 `tests/test_v370.py`（29 条：标记分层、ensemble 口径、产物字段、
  eligibility/skipped、交互复核、summary、正则正负样本、W 运行时画像）与 `tests/test_validators_coverage.py`（25 条）。
- 覆盖率：行 58.27% → **66.40%**，分支 47.42% → **56.49%**，综合 54.79% → **63.22%**；
  `persona_validator` 27.49% → 75.4%，`canon_checker` 40.51% → 67.6%。

### Known limits
- 阶段推断仍是**基于词表与元数据的启发式**，不是剧情时间线对齐。没有强标记的行只能是 `low`；
  `--interactive` 是当前唯一的人工兜底，适合少量关键角色，不适合批量。
- 覆盖率提升集中在两个验证器与新增路径，`prts_client`（40.5%）、`game_data_parser`（39.2%）、
  `version_manager`（34.5%）仍偏低，属下一轮工作。

---

## [3.6.3] — 2026-12-16

### Fixed
- **对话对象误判**：`infer_interlocutor_from_content` 原来用 `(你|您).{0,5}{角色名}` 判断称呼，
  把「你啊，阿米娅身上的那个」「这就是你和凯尔希在这里…」这类**只是提到名字**的句子
  也判成对话对象，凭空给关系图加了 `dialogue` 边（W 样例里对凯尔希、阿米娅各多一条 0.35 边）。
  现在只认句首称呼、逗号后的句末称呼、`你是/你就是/想必是` 身份句三类明确信号。
- **标题已映射为「无对话对象」时不再被内容推断覆盖**：如战斗结算类标题，避免又凭空补出对话对象。
- 文档维度口径统一：`README_EN.md`、`docs/ARTIFACTS.md`、`docs/FIDELITY.md` 由「7 维」改为「8 维」。
- `README.md` 的 FAQ「为什么有时 `relationship_graph.json` 是空的？」改为与实际实现一致的说明
  （三层可回溯证据 + `--operator-db` 补名库）。

### Tests
- 356 passed（+2：对话对象推断忽略提及、标题映射为 None 时不回退内容推断）。

---

## [3.6.2] — 2026-12-16

### Fixed
- **`--output-dir` 契约**：`skill_writer` 新增 `--output-dir`，`pipeline.step_write` 直接传完整目录。
  修复 README 快速开始把 `meta.json` / `SKILL.md` / `versions/` 写到父目录下 `slug` 同名目录的问题
  （输出目录末级名不再必须等于 slug）。
- **新角色引导流程**：`context_annotator` 的 `--knowledge-md` 改为可选，缺失时不再跳过整步标注，
  也不再回填特蕾西娅的默认时间线；`pipeline --strict` 在没有任何可验证源文件时返回失败（此前静默通过）。
- **`data_injector`**：默认输出不再跳过 `relationships` 段；`format_speech_acts` 兼容
  `global/global_raw/behavioral_patterns[].rule` 新结构；`format_fingerprint` 读取自然意象的
  `density/interpretation` 字段；输出 `annotated_relations[].trajectory` 关系演变。
- **`persona_validator` 评分口径**：没有可测规则的层不再记 100 分，也不计入总分权重
  （按剩余层归一化），输出 `scored_layers`；全无可测规则时标记「未评分」。
  样例 W 的综合分由 80.1（B）回到 73.4（C），Layer 2 的 22.2 分不再被虚高的 100 分掩盖。
- **`temporal_slicer`**：无原始样本时不再伪造 `p_value` / `effect_size`（置 `null` 并注明未检验）；
  修复 Mann-Whitney 连续性校正方向；规则置信度按最小样本量折减（<5 条切片不生成规则，
  <20 条线性打折），规则新增 `sample_size` / `low_sample`。
- **`dialogue_fingerprint`**：标点过滤正则补齐 ASCII 标点，`"....."` 不再成为第一口头禅。
- **`canon_checker`**：`check_character_consistency` 改读 `layer0_rules`（兼容旧键）并在
  `--sources` 含 persona 时自动运行；设定声明提取容忍 markdown 加粗；阵营沿革按集合交集判相容
  而非一律 conflicted；G001 减少对「整合运动领袖塔露拉」这类他人描述的误报。
- **`context_annotator`**：`--interactive` 真正生效（逐条复核低置信度时期）；语音标注接入
  `classify_situation_v2` 与 `infer_interlocutor_from_content` 多信号路径；`phase_inferrer`
  移除未实现的 `--interactive` 参数。
- **其他**：`OPERATOR_DEFAULT_PHASE["W"]` 改为 `babel`（与 PRTS 分类及文档一致）；
  `parse_local_file` 补齐 `name_zh/slug/source_url`；`skill_writer` 缺参走 `usage_error`（退出码 2）；
  空名字兼容 API 不再触发 `op-da39a3ee` 兜底；删除根目录重复的 `prompts/` 副本。

### Tests
- 354 passed（+27：`tests/test_regression_v362.py`）
- 覆盖率：行 58.27% / 分支 47.42% / 综合 54.79%（v3.6.1 为 54.71 / 43.59 / 51.15）

---

## [3.6.1] — 2026-10-27

### Fixed
- **关系抽取对真实剧情数据召回 0**（QA 报告 R1）：旧实现只消费 `context.json` 的
  `annotated_relations`（标注器从不填充），且读了 `character` 即丢、行内
  `interlocutor` 完全未用——真实语料永远是 0 边。现按三层可回溯证据补链：
  1. **说话人限定模式**（第一人称关系表述，如「我最信任的战友」→ trust）
  2. **dialogue**——行内对话对象（语音行元数据级证据）
  3. **mention**——同行文本提及的已知角色（共现证据，置信阈值比关键词更严）
  证据 `sources` 统一为台词行 id，可在 persona 文档中回溯；输出全 0 边时报告
  带 `inferred_edges` 并打告警，便于区分「语料不足」与「运行失败」。
- **Prompt 模板只进 sdist 不进 wheel**：`prompts/` 迁入包内 `tools/_prompts/`，
  新增 `assets.prompts_dir()` / `prompt_file()` / `missing_prompt_files()`
  （环境变量 `ARKNIGHTS_PROMPTS_DIR` 可覆盖；旧仓库根布局自动兼容）。
  CI 与 Release 工作流对模板数量（7 个 md）加断言。
- **mypy 125 → 0 错误**，CI 类型检查从 `continue-on-error` 转为阻断项。
- **新增 `docs/ARTIFACTS.md`**：产物契约（谁写谁读、`--resume` 判据、边类型与
  证据口径）的人类可读版。

### Changed
- **模板路径变更**：`prompts/*.md` → `tools/_prompts/*.md`。`SKILL.md` /
  `AGENTS.md` / README / CONTRIBUTING 中的引用已同步更新；克隆旧仓库布局的
  工作副本仍可被 `assets.prompts_dir()` 兜底识别。
- 行为说明：关系图输出较 v3.6.0 有意变化（新增边类型 `dialogue` / `mention`），
  金标准文件 `refactor/golden_temporal_relations.json` 已随新行为重录。

### Tests
- 327 passed（+16：`tests/test_regression_v361.py`，逐条对应召回修复的可观察断言）
- 覆盖率：行 54.7% / 分支 43.6% / 综合 51.2%（v3.6.0 为 51.0 / 38.7 / 47.0）

---

## [3.6.0] — 2026-10-27

一次**行为保持型**重构：产物字段集合、判定阈值、CLI 参数全部向后兼容；
对外可见变化集中在「产物更全 / 退出码更诚实 / 安装态可用」，其中 3 项为
**minor breaking**（见 §3），已在下方逐条标注。

### 1. 新增（Added）

#### 1.1 产物文件（`--step analyze` / `--step validate` 新增落盘）

改造前分析工具只把结果 print 到 stdout，父进程只截留 200 字符日志，
导致 `data_injector` 的 3 个 section 恒「数据不可用」。现在每个工具都会落盘，
文件名统一由 `tools/artifacts.py` 提供（单一契约源，禁止再写字面量）：

| 产物 | 生产者 | 消费者 |
|---|---|---|
| `fingerprint.json` | `dialogue_fingerprint.py` | `data_injector.py`（fingerprint 段） |
| `speech_act_profile.json` | `speech_act_analyzer.py` | `data_injector.py`（speech_acts 段） |
| `temporal_slices.json` | `temporal_slicer.py` | `data_injector.py`（temporal 段） |
| `relationship_graph.json` | `relationship_graph.py` | `data_injector.py` / `data_injector.py`（relationships 段） |
| `validation.json` | `persona_validator.py`（`--step validate`） | CI / 人工复核 |
| `persona_validation.json` | `canon_checker.py`（`--step validate`） | CI / 人工复核 |

> **minor breaking**：输出目录会多出 4–6 个 json 文件。对目录做 `diff`/`rsync`
> 比对的脚本会看到差异；均为**新增**，不覆盖任何既有文件。

#### 1.2 模块与公共设施

- `tools/artifacts.py`：产物文件名 / 步骤→产物映射 / 分析工具表（唯一契约源）。
- `tools/cli.py`：退出码常量 + `finish()` + `safe_print()` + `require_assets()`。
- `tools/assets.py`：`load_json_or()`（读 JSON 失败回退内建值）、
  `data_dir()` / `data_file()` / `project_root()` / `default_base_dir()` /
  `assert_data_assets()`。
- `shared_utils.read_text_utf8()`：`utf-8-sig` → `utf-8` → `gb18030` 三档解码，
  命中最后一档必 `logger.warning`。全库 32 个读取点改用。
- `shared_utils.atomic_write_text()`：原子写文本（临时文件 + `os.replace`）。
- `shared_utils.split_sentences(text, keep="")`：新增 `keep` 参数，
  让各模块**保留各自的标点集**（实现 1 份、行为 N 份），避免合并标点集改变数值。
- `constants.PHASE_ORDER` 由 3 项扩为 6 项，并新增 `PHASE_SORT_INDEX`。
- `constants.CONFIDENCE_TO_STRENGTH`：`high/medium/low → 0.9/0.6/0.3`。
- `persona_validator.LAYER_WEIGHTS`：六层评分权重提为模块级常量（数值未变）。

### 2. 变更（Changed）

- **`data/` → `tools/_data/`（资产搬迁）**：6 个 JSON 移入包内，wheel 安装后可被
  `assets.data_dir()` 找到。仓库根 `data/` 仍被**优先探测**（用户本地魔改继续生效），
  也支持 `ARKNIGHTS_DATA_DIR` 显式覆盖。四级解析顺序：
  `ARKNIGHTS_DATA_DIR` → `<项目根>/data` → `tools/_data` → `importlib.resources`。
- **退出码统一为 0 / 1 / 2**：`0` 成功（含 `list` 查无结果、`--dry-run`）、
  `1` 运行期失败、`2` 用法/前置错误（含 `confirm_required`、资产自检失败）。
  stdout 的 JSON 内容与格式**完全不变**，只有进程码变化。
  > **minor breaking**：`skill_writer --action delete` 未加 `--force` 由 `exit 0` 变 `exit 2`。
- **`meta.json` 改为字段级 merge**：用户域（`corrections_count` / `impression` /
  `created_at` / `tags` / `knowledge_sources`）已有即保留；工具域（`slug` / `name` /
  `name_en` / `version` / `updated_at`）以本次为准；`profile` 深层 merge。
  逃生口：`ARKNIGHTS_META_RESET=1` 强制覆盖。
- **slug 兜底改为确定性哈希**：`hash(name)` → `sha1(name)[:8]`，跨进程稳定；
  且降级日志级别由 warning 提升为 error。
- **剧情文件名双读**：写 `story_data.json`；读取时若只有旧名 `story.json` 仍可命中，
  并 `logger.warning` 提示重跑 fetch。
- **`compare_metrics` 与 `compare_metrics_v2` 合一**：`compare_metrics(base, comp, *,
  with_significance=False, base_values=None, comp_values=None)`；
  `compare_metrics_v2` 变薄包装。默认输出字段集合与顺序保持原样。
  话语行为的遍历顺序固定为 **type 字典序**（`sorted()`），消除
  `PYTHONHASHSEED` 导致的输出顺序漂移。
- **关系抽取改倒排索引**：全文分句 1 次 + 「实体→句号集合」索引 1 次，
  复杂度 O(E²·N) → O(N·E + P·S)。实测 30 实体 / 10.1k 字：**268.8 ms → 72.7 ms（3.7×）**；
  真实语料（4.9k 字）：**8.7 ms → 1.3 ms**。分句标点集、共现谓词、方向判定、
  可信度计算逐行未改。
  > 已知上限：剩余耗时集中在 `RELATIONSHIP_PATTERNS`（约 20 条正则）对每个共现对 ×
  > 相关句段的匹配，该表属产品语义（设计明确禁止改动），故不再继续优化。
  > 若需再降一个量级，需另立工序（按关键词前缀预筛）。
- **关系抽取的实体顺序改为确定序（修既存缺陷）**：`extract_entities()` 原先直接迭代
  Aho-Corasick 返回的 `set[str]`，使**多条关系的顺序**（以及 `from`/`to` 朝向）随
  `PYTHONHASHSEED` 漂移，同一输入两次运行会得到不同产物。现改为按模式标签字典序迭代。
  证据：
  - `relationship_graph.py --context-json operators/te-lei-xi-ya/context.json`：
    `PYTHONHASHSEED=1/7/99` 三次输出 **md5 完全相同**（`25d08a8f…`，1 edge / 2 nodes）
  - 30 实体 / 10.1k 字语料：改前 3 个 seed 得到 3 个不同 md5，改后三次完全一致
  - 内容不变：两个真实 context 的边集合与 canonicalize 后逐字段一致；30 实体语料上
    「(无序实体对, type)」多重集合完全一致（仅 1/337 条边的朝向因 `_detect_direction`
    对 (e1, e2) 非对称而变化，而该朝向在改前本就是 seed 随机的）
- **7 个 `analyze_*` 收敛为薄包装**：委托 `_result_*(_collect_all_metrics(...))`
  （生产链路同一实现），公开名、签名、返回结构不变，删除重复实现约 390 行。
- **`analyze_catchphrases` 等价预筛**：分句标点前置判断 + 正则预编译；
  阈值 `_CN_CHAR_FREQ_BASELINE=0.003`、`significance > 2.0` **未改**。
- **`story_extractor` 章节级时期推断**：`infer_phase()` 由「逐条台词」改为
  「按章节推断一次 + 本地场景判断」，最坏情况下的 O(台词数) 次 HTTP 降为 O(章节数)。
- **`context_annotator` 新增 `stats.interlocutor_distribution`**（并双写顶层同名键）；
  `data_injector` 双读 `stats.*` / 顶层。
- **`data_injector` 关系字段双读**：`to`→`target`→`name`；
  `strength` 数字直用，字符串 `confidence` 走 `CONFIDENCE_TO_STRENGTH` 映射；
  证据数 `len(sources)`→`evidence_count`→`count`；优先 `annotated_relations`。
- **`persona_validator` 评分字段**：`violated` 改为 `len(violations)`（不再把
  「不可自动检测」算作违反），新增 `untestable`；`score` 计算式未变。
- **`relationship_graph` 中文引号判断**：引号集合改为 `{"\"", "“", "”", "「", "『"}`，
  修复「两操作数相同 → 中文弯引号永不命中」。
- **`relationship_graph` 时期排序**：消除 `phases_sorted.index()` 的位置硬编码，
  改用 `PHASE_SORT_INDEX`（避免未知时期抛 `ValueError`）。
  > **minor breaking**：`temporal_slices.json` 内 `slices` 的键顺序可能变化，键集合不变。
- **写盘统一原子化**：`--output` 的 7 处 `Path.write_text` 全部改 `atomic_write_text`
  （临时文件 + `os.replace`，中断不再产生半截文件）。
- **`--base-dir` 默认值不再依赖 CWD**：`None` → `assets.default_base_dir()`
  （`ARKNIGHTS_OPERATORS_DIR` → `<项目根>/operators` → `./operators`）。
  CLI 显式传参仍最高优先。
- **`pipeline` 子进程调用**：补 `encoding="utf-8"`、`errors="replace"`、
  `timeout`（`PipelineConfig.tool_timeout`，默认 1800s）。
- **`--resume` 判据更诚实**：`analyze` 检查 4 个自身产物（存在且 `size>0`），
  不再因 `context.json` 存在而误跳过。

### 3. 修复（Fixed）

- 分析产物不落盘 → `data_injector` 恒「数据不可用」（P0）。
- `story_data.json` / `story.json` 文件名错配 → 剧情对话 100% 丢失（P0）。
- `meta.json` 无条件重写 → 用户 `corrections_count` 从 7 被清零（P0）。
- `_STEP_ARTIFACTS["analyze"] = ["context.json"]` → `--resume` 必跳过分析（P1）。
- `step_validate` 忽略子工具返回值、无条件 `return True` → `--strict` 承诺失效（P1）。
- UTF-8 BOM / GBK 文件读取崩溃（32 处读取点）。
- GBK 控制台遇 `⚠️`（U+26A0）`UnicodeEncodeError` 崩溃。
- `mkdir(exist_ok=True)` 缺 `parents=True`（深层路径创建失败）。
- `version_manager` 归档副本 meta 不自洽（`backup_at`/`version` 缺失 → `list` 恒 `unknown`）。
- `game_data_parser` 的 `except RuntimeError` 是死分支（取数链路从不抛该异常），
  断网时直接崩溃；改为 `except (urllib.error.URLError, OSError)` 真实降级。
- `game_data_parser` 的 `report["missing_fields"]` 与 `expected_fields` 同一列表对象，
  后续 `append` 会污染常量，改为 `list(...)` 拷贝。
- `context_annotator._get_default_phase(operator_data=None)` /
  `dialogue_fingerprint._lines_to_dialogues(source_filter=None)` 的类型标注与默认值不一致。

### 4. 打包 / 配置 / 门禁

- `pyproject.toml`：`version = 3.6.0`；新增 `[tool.setuptools.package-data]`
  `tools = ["_data/*.json"]`。
- 新增 `MANIFEST.in`（sdist 含 `tools/_data/*.json`、`prompts/*.md`、`docs/*.md`）。
- `tests/test_comprehensive.py`：`DATA_DIR` 改为 `assets.data_dir()`（唯一测试改动）。
- `.gitignore`：新增 `.ruff_cache/`。
- CI：新增 `windows-latest`（仅 3.12）、`timeout-minutes: 30`、
  覆盖率门禁 `--cov-fail-under=44`（地板值）、wheel 资产冒烟 job。

### 5. 已知限制（Known limitations）

- `atomic_write_text` 以 `newline=""` 写出，即**文本产物统一 LF**（Windows 上不再被翻译成
  `\r\n`）。字符内容与旧实现逐字相同，仅换行字节在 Windows 上变化；换来的是
  Linux/Windows 产物可直接逐字节比对。
- 覆盖率（`branch = true`）：定门禁时实测行覆盖 49.02% / 分支 36.12% / 综合 **44.87%**，
  故 CI 门禁取 `--cov-fail-under=44`（地板值，保留缓冲；取 45 会卡在边界上成为假门槛）。
  随后 QA 补充 `tests/test_regression_v360.py`，综合已升至 **47.04%**（行 51.00% / 分支 38.70%，
  310 passed），余量充足。详见 `tests/COVERAGE.md`。

---

## [3.5.1] — 之前

见仓库 git 历史与 `README.md` 的功能章节。
