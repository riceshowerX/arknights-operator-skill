---
name: create-operator
description: "Distill an Arknights operator into an AI character Skill (Knowledge + Layer 0-5 Persona) using the unified Python pipeline and evidence briefs, then write, validate and refine persona.md and knowledge.md, or evolve and correct an existing operator Skill. Use when the user wants to create, generate, distill or build an Arknights operator character Skill, mentions /create-operator or creating a character skill from Arknights lore, or asks to add new lore, correct how an operator speaks, back up or roll back an operator Skill. | 将明日方舟干员/角色蒸馏为可挂载的角色 Skill（知识库 + 分层人格 + 原声证据校验）；当用户说创建/生成/蒸馏明日方舟角色 Skill、想做一个 XX 的干员 Skill、给已有角色追加剧情资料、纠正角色说话方式（「她不会这样」）或回滚角色版本时使用。"
allowed-tools: Read, Write, Edit, Bash
metadata:
  version: "3.9.1"
  argument-hint: "[operator-name-or-slug]"
  user-invocable: "true"
---

> **Language / 语言**: 根据用户第一条消息的语言回复（中文用户用中文，英文用户用英文），全流程保持一致。

# 明日方舟角色 Skill 创建器（v3.9.1 · 单主干工作流）

## 核心分工（最重要）

- **Python 流水线（`pipeline.py`）负责确定性工作**：拉取 PRTS 档案与剧情、语境标注、指纹/话语行为/关系/时序量化、设定与人格校验、生成骨架、证据简报 `agent_brief.md` 和入戏版 `SKILL.md`。
- **你（AI Agent）只做机器做不了的三件事**：与用户确认需求与资料来源、依据证据简报撰写 `knowledge.md` 与 `persona.md`、根据校验报告定向修订正文。
- **禁止绕开 `pipeline.py` 手敲十几条散装分析命令**：那既浪费上下文又容易传错路径。所有产物放在角色目录内（默认 `operators/<slug>/`），不要把中间 JSON 散落写到 `/tmp`。

## 路径约定

以下命令中的 `$SKILL_DIR` 指**本 `SKILL.md` 所在的仓库根目录**（包含 `tools/` 与 `pyproject.toml`）。执行前可先：
```bash
export SKILL_DIR="<本 SKILL.md 所在目录的绝对路径>"
```
或者将下文 `$SKILL_DIR` 直接替换为该绝对路径。角色产物目录记为 `$OP_DIR`（默认 `$SKILL_DIR/operators/<slug>`；若传了 `--output-dir`，以它为准）。

---

## 流程 A：从零创建角色 Skill

### 1. 轻量确认需求

- 只确认**角色名称/代号**（用户已给出就直接用，不要重复问）。
- 可选问一句「想侧重哪个时期或哪段关系？」；用户给了资料或印象就直接采纳，不一次抛出多张问卷。

### 2. 跑统一流水线，产出量化数据与证据简报

**情况 1：默认从 PRTS Wiki 获取（联网可用时）**
```bash
python3 "$SKILL_DIR/tools/pipeline.py" --name "<角色中文名>" --json
```
- 建议：有明确剧情章节时用 `--chapter "章节名"`（可多次）或 `--discover 前缀`（如 `--discover DM`）补充剧情对话。只用语音档案也能跑，但人物关系与场景口吻覆盖会窄很多。
- 若网络不可用、已有本地原始数据或不希望联网：加 `--skip-fetch`（此时运行期间自动进入离线保护，且要求 `$OP_DIR/operator_data.json` 已存在）。

**情况 2：用户提供本地资料文件或粘贴长文本**
```bash
mkdir -p "$OP_DIR"
# 若资料是粘贴文本，先将其保存为 "$OP_DIR/source_material.md"（保留用户原文，不改写事实）
python3 "$SKILL_DIR/tools/game_data_parser.py" --source local --file "$OP_DIR/source_material.md" --output "$OP_DIR/operator_data.json"
python3 "$SKILL_DIR/tools/pipeline.py" --name "<角色中文名>" --output-dir "$OP_DIR" --skip-fetch --json
```
（本地 Markdown 顶部若有 `---` frontmatter 且写了 `name_zh: 角色名`，解析更完整；即使没写，`pipeline.py` 也会自动用 `--name` 回填角色名。）

**如何读结果**：流水线日志输出在 stderr；加 `--json` 后 **stdout 最后一行是单行 JSON 报告**（最后一行用 JSON 解析即可）：
- `status`：本次运行宏观状态（`completed` / `awaiting_draft` / `skeleton_only` / `failed` / `dry_run`）。
- `overall_status`：目录整体交付状态（`in_progress` / `awaiting_draft` / `needs_revision` / `ready`）。
- `next_action`：下一步动作对象（含 `action`、`brief_path`、`files`、`after_write_command` 或 `command`）。
- `missing_deliverables`：尚缺或为空的白名单正文文件名列表（`knowledge.md` / `persona.md`）。

> **退出码契约（v3.9.0 起）**：
> - **非严格模式**：流水线数据步骤全部跑完、正等 AI 写正文的 `awaiting_draft` 是**正常的人机交接态，退出码为 0**，不要向用户报告“运行失败”。
> - **`--strict`（严格/验收模式）**：缺正文、Persona 总分 <60、无源可验证或存在设定冲突/误区警告时返回退出码 **1**。
> - 只有用户明确说“先只要个空骨架看看”时才加 `--allow-incomplete`；不要用它掩盖本该完成的正文交付。

### 3. 读取证据简报并撰写正文

1. 用 Read 读取简报 `$OP_DIR/agent_brief.md`（若 `next_action.brief_path` 给了具体路径则以它为准）：
   - **第 0 节**：写作硬契约（必须使用的二级标题 `## Layer 0`–`## Layer 5` 与 `## Correction 记录`、Layer 2 必须含 `- 自称：` / `- 口头禅：` / `- 高频词：` 三个字段行）；
   - **第 2 节**：上轮校验未达标项与改进建议（修订时优先看这里）；
   - **第 3–5 节**：量化数据约束、**原声台词证据库**（按对话对象/话语行为/场景分组的真实台词）与时间线骨架。
2. 需要完整段落模板时，按需 Read `$SKILL_DIR/tools/_prompts/knowledge_builder.md` 与 `persona_builder.md`（`persona_builder.md` 内含唯一完整闭合的权威结构）。
3. 用 Write 把正文写入 `$OP_DIR/knowledge.md` 与 `$OP_DIR/persona.md`：
   - **Layer 2 示例台词**必须模仿简报第 4 节原声的句式、停顿与语气创作，禁止写「她会温柔地说」或「省略号频率 17%」这类解说腔；
   - **规则要具体可检验**，遇到跨时期差异写清时期条件（如「（巴别塔时期）…」），不要写一刀切的假话；
   - **严禁串味**：不得把参考样例角色（如特蕾西娅）的经历、关系或口癖写进其它角色；仅当本次角色就是**特蕾西娅**时，才可 Read `$SKILL_DIR/docs/presets/theresa.md` 作为考证预设参考。

### 4. 严格自检与定向修订闭环

```bash
python3 "$SKILL_DIR/tools/pipeline.py" --name "<角色中文名>" --output-dir "$OP_DIR" --resume --strict --json
```
（也可以直接执行简报第 6 节给出的 `after_write_command`，记得把其中的 `python3 tools/pipeline.py` 路径按 `$SKILL_DIR` 修正。）

- **退出码为 0（`status` 为 `completed`）**：两份正文均已通过严格校验。工具链已自动：
  - 把 `meta.json` 的 `delivery_status` 更新为 `ready`；
  - 从最新 `persona.md` 提取核心底线与禁忌同步进 `$OP_DIR/SKILL.md`（该 `SKILL.md` 含合规 frontmatter 与入戏指令，可直接挂载 `$OP_DIR` 作为角色 Skill 使用）。
  向用户展示角色定位摘要、产物目录与挂载方式即可交付。
- **退出码非 0（`status` 为 `failed`）**：
  1. Read `$OP_DIR/persona_validation.json` 与 `$OP_DIR/validation.json`（或运行 `python3 "$SKILL_DIR/tools/agent_brief.py" --slug "<slug>" --output-dir "$OP_DIR"` 查看刷新后的简报第 2 节修订清单）；
  2. **定向修改正文**而不是全文重写：规则被原声违反 → 改成符合原声的条件化表述（不要为刷分把 Layer 0 删空）；口头禅/高频词没检测到 → 检查 Layer 2 三个 `- 字段：` 行；设定冲突 → 修正 `knowledge.md` 的事实错误；
  3. 再次运行上面的 `--resume --strict --json`（`validate` 在 `--resume` 下**永不跳过**，每次必重新评分），循环至退出码 0。

---

## 流程 B：查询进度与断点续跑

只读查询（不联网、不写盘，直接输出格式化 JSON）：
```bash
python3 "$SKILL_DIR/tools/pipeline.py" --name "<角色中文名>" --status
# 或：python3 "$SKILL_DIR/tools/pipeline.py" --slug <slug> --status
# 或：python3 "$SKILL_DIR/tools/pipeline.py" --output-dir "$OP_DIR" --status
```
拿到 JSON 后直接按其中的 `next_action` 继续（例如 `in_progress` 时执行 `command` 续跑，`compose_draft` 时读简报写正文）。

---

## 流程 C：进化模式

### 追加新资料（用户说「我有新剧情/新语音」「追加资料」）
1. **先备份**：`python3 "$SKILL_DIR/tools/version_manager.py" --action backup --slug "<slug>"`（自定义目录加 `--base-dir "<父目录>"`）。
2. 将新资料保存到 `$OP_DIR` 下的素材文件，刷新流水线数据（若新资料是本地档案补充，可用 `game_data_parser.py --source local` 生成补充 JSON 或合并语音条目到 `operator_data.json` 后运行 `pipeline.py --name "<角色中文名>" --output-dir "$OP_DIR" --skip-fetch --json`），阅读刷新后的 `agent_brief.md`。
3. 把新事实/关系合并进 `knowledge.md`，把新语气证据吸收进 `persona.md`（**保留原有 `Correction 记录` 不删**）。
4. 执行流程 A 第 4 步的 `--resume --strict` 校验，确认分数与设定一致性没有倒退。

### 对话纠正（用户说「不对」「她不会这样」「她应该是」）
详细交互与格式遵循 `$SKILL_DIR/tools/_prompts/correction_handler.md`，核心规则如下：
1. 先备份版本（`version_manager.py --action backup`）。
2. **写入位置**：
   - 背景事实、人物关系、时间线错误 → 追加到 `knowledge.md` 的 `## Correction 记录`；
   - 沟通口吻、情绪反应、性格与决策表现 → 追加到 `persona.md` 的 `## Correction 记录`，格式 `- [场景：{场景}] 不应该 {旧行为}，应该 {新行为}`。
3. **统一优先级契约（与 `SKILL.md` 生成物、`persona_builder.md` 完全一致）**：
   - `Layer 0`（核心性格）与 `Layer 5`（禁忌底线）**本体条目优先级最高**，不可被下位规则突破；
   - `Correction 记录` 对 **`Layer 1–4` 细节与知识事实**优先于对应层原文，同小节内**序号越大越新越优先**；
   - 若纠正涉及 `Layer 0` / `Layer 5` 本体：先与用户确认理解，然后**直接修改 Layer 0 / Layer 5 本体条目**，并在 `Correction 记录` 注明「已同步至 Layer 0/Layer 5 本体」，不留互相矛盾的两条记录。
4. **确认时机**：
   - 直接写入：用户附原文引用、明确官方设定出处、或明确事实性错误；
   - 先确认再写：主观理解冲突、表达模糊需确认，或修改 Layer 0 / Layer 5 本体条目。
5. 更新 `meta.json` 的 `corrections_count`（+1），然后运行：
   ```bash
   python3 "$SKILL_DIR/tools/pipeline.py" --name "<角色中文名>" --output-dir "$OP_DIR" --step validate --strict --json
   ```

---

## 管理命令速查（均为真实 Python CLI，不是平台斜杠命令）

| 目的 | 命令（在仓库根执行，或把 `tools/` 换成 `$SKILL_DIR/tools/`） |
|------|------|
| 列出全部角色 Skill | `python3 tools/skill_writer.py --action list` |
| 查看某角色历史版本 | `python3 tools/version_manager.py --action list --slug <slug>` |
| 手动备份当前版本 | `python3 tools/version_manager.py --action backup --slug <slug>` |
| 回滚到指定版本（先自动备份当前版） | `python3 tools/version_manager.py --action rollback --slug <slug> --version <版本号> --backup` |
| 删除角色（执行前须用户二次确认） | `python3 tools/skill_writer.py --action delete --slug <slug> --force` |
| 单独重建证据简报 | `python3 tools/agent_brief.py --slug <slug> --output-dir <角色目录>` |
| 单独跑设定交叉验证 | `python3 tools/canon_checker.py --sources <dir>/knowledge.md <dir>/persona.md --output <dir>/validation.json` |

---

## 版权与资料边界

- 本工具面向非商业二次创作与角色研究；游戏文本与设定的权利归原作方所有。
- 写入 `knowledge.md` 的知识与台词引用用于支撑角色对话与事实依据，避免整段照搬大段未公开或受限制原文。
