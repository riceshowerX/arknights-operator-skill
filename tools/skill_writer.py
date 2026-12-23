#!/usr/bin/env python3
"""
Skill 文件管理器 - 用于列出和管理已创建的角色 Skill

meta.json 写入策略（P0-3 修复）：
    旧行为是无条件全量覆盖，重跑 `--action create` 会把用户积累的
    `corrections_count`（实测 7 → 0）与 `impression` 静默清零。
    新行为是字段级 merge：
      - 用户域（受保护）：corrections_count / impression / created_at /
        tags / knowledge_sources —— 已有则保留；
      - 工具域（受管）：slug / name / name_en / version / updated_at —— 以本次为准；
      - profile 深层 merge：用户填的 faction 不被 "unknown" 覆盖。
    逃生口：设置环境变量 ARKNIGHTS_META_RESET=1 可强制全量覆盖（重置）。

失败返回非 0，见 CHANGELOG 3.6.0。
"""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# 确保 tools 目录在 import 路径中，支持从任意位置运行
_TOOLS_DIR = Path(__file__).parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

import assets
import cli
from shared_utils import atomic_write_json, atomic_write_text, load_json_safe, read_text_utf8, validate_slug

# ──────────────────────────────────────────────
# meta.json 字段分区（见模块 docstring）
# ──────────────────────────────────────────────

# 用户域：已有值一律保留（工具不得覆盖）
_PROTECTED_FIELDS: tuple[str, ...] = (
    "corrections_count",
    "impression",
    "created_at",
    "tags",
    "knowledge_sources",
)

# 工具域：一律以本次生成的值为准
_MANAGED_FIELDS: tuple[str, ...] = (
    "slug",
    "name",
    "name_en",
    "version",
    "updated_at",
)

# 视为「无信息」的占位值（不覆盖有意义的值）
_PLACEHOLDER_STRINGS = frozenset({"", "unknown", "Unknown"})


def _is_placeholder(value) -> bool:
    """判断一个值是否为「无信息」占位值（None / 空串 / unknown / 空容器）"""
    if value is None:
        return True
    if isinstance(value, str):
        return value in _PLACEHOLDER_STRINGS
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) == 0
    return False


def _merge_profile(default_profile: dict, existing_profile: dict) -> dict:
    """profile 深层 merge：用户填写的有效值不被默认占位值覆盖"""
    base = default_profile if isinstance(default_profile, dict) else {}
    profile = dict(base)
    items = existing_profile.items() if isinstance(existing_profile, dict) else []
    for key, value in items:
        if _is_placeholder(value) and not _is_placeholder(profile.get(key)):
            # 已有侧是占位值，保留默认侧的有效值
            continue
        profile[key] = value
    return profile


def merge_meta(defaults: dict, existing: dict) -> dict:
    """按字段分区合并 meta.json（用户域保留、工具域覆盖、profile 深层 merge）

    Args:
        defaults: 本次生成的默认 meta
        existing: 磁盘上已有的 meta（可为空 dict）

    Returns:
        合并后的 meta（新 dict，不修改入参）
    """
    defaults = defaults if isinstance(defaults, dict) else {}
    existing = existing if isinstance(existing, dict) else {}
    merged: dict = dict(defaults)

    # 1) 用户域：已有则保留
    for field in _PROTECTED_FIELDS:
        if field in existing:
            merged[field] = existing[field]

    # 2) 工具域：以本次为准
    for field in _MANAGED_FIELDS:
        if field in defaults:
            merged[field] = defaults[field]

    # 2b) 唯一一处对「工具域一律覆盖」的收窄：version 是用户版本链的状态，
    #     重跑 create 若把 v1.1 重置成 v1.0，会与 versions/ 目录里的存档脱节。
    #     因此已有非空 version 时保留（想重置用 ARKNIGHTS_META_RESET=1）。
    existing_version = existing.get("version")
    if isinstance(existing_version, str) and existing_version and "version" in defaults:
        merged["version"] = existing_version

    # 3) profile 深层 merge
    merged["profile"] = _merge_profile(defaults.get("profile", {}), existing.get("profile", {}) or {})

    # 4) 保留 defaults 未声明的既有键（避免丢失 backup_at / rolled_back_* 等历史字段）
    for key, value in existing.items():
        if key not in merged:
            merged[key] = value

    return merged


def _meta_reset_forced() -> bool:
    """是否强制覆盖 meta.json（ARKNIGHTS_META_RESET=1）"""
    return os.environ.get("ARKNIGHTS_META_RESET", "") == "1"


def _resolve_base_dir(base_dir: str | None) -> Path:
    """解析 operators 基础目录。

    ``base_dir`` 显式传入时优先；为 ``None`` 时走
    :func:`assets.default_base_dir`（env → 项目根/operators → ./operators），
    这样在任意 CWD 下都能查到同一批 Skill。
    """
    return Path(base_dir) if base_dir else assets.default_base_dir()


def list_skills(base_dir: str | None = None) -> dict:
    """
    列出所有已创建的 Skill

    ``base_dir=None`` 时使用 ``assets.default_base_dir()``；目录不存在仍返回
    ``{"success": True, "skills": []}``（保持 3.x 的下游语义）。
    """
    base_path = _resolve_base_dir(base_dir)

    if not base_path.is_dir():
        return {"success": True, "skills": []}

    skills = []

    for skill_dir in sorted(base_path.iterdir()):
        if not skill_dir.is_dir():
            continue
        # 跳过非 Skill 目录（如 versions、隐藏目录）
        if skill_dir.name.startswith(".") or skill_dir.name == "versions":
            continue
        # 确认是有效的 Skill 目录（包含 SKILL.md 或 meta.json）
        has_skill_md = (skill_dir / "SKILL.md").exists()
        has_meta = (skill_dir / "meta.json").exists()
        if not has_skill_md and not has_meta:
            continue

        meta_path = skill_dir / "meta.json"

        if meta_path.exists():
            meta = load_json_safe(meta_path)
            if not isinstance(meta, dict):
                print(f"警告：无法读取 {meta_path}", file=sys.stderr)
                meta = {}

            profile_raw = meta.get("profile")
            profile: dict = profile_raw if isinstance(profile_raw, dict) else {}
            skills.append(
                {
                    "name": meta.get("name", skill_dir.name),
                    "slug": meta.get("slug", skill_dir.name),
                    "version": meta.get("version", "unknown"),
                    "game": profile.get("game", "明日方舟"),
                    "faction": profile.get("faction", "unknown"),
                    "identity": profile.get("identity", "unknown"),
                    "created_at": meta.get("created_at", "unknown"),
                    "updated_at": meta.get("updated_at", "unknown"),
                    "path": str(skill_dir),
                }
            )
        else:
            skills.append(
                {"name": skill_dir.name, "slug": skill_dir.name, "version": "unknown", "path": str(skill_dir)}
            )

    return {"success": True, "skills": skills}


def _validate_skill_dir(skill_dir: Path) -> list[str]:
    """
    校验 Skill 目录结构是否完整，返回缺失项列表
    """
    required_files = ["SKILL.md", "meta.json"]
    required_dirs = ["versions"]
    missing = []
    for f in required_files:
        if not (skill_dir / f).exists():
            missing.append(f)
    for d in required_dirs:
        if not (skill_dir / d).is_dir():
            missing.append(d + "/")
    return missing


def delete_skill(slug: str, base_dir: str | None = None, force: bool = False) -> dict:
    """
    删除指定的 Skill
    """
    import shutil

    slug = validate_slug(slug)
    skill_dir = _resolve_base_dir(base_dir) / slug

    if not skill_dir.is_dir():
        return {"success": False, "error": f"Skill {slug} 不存在"}

    # 校验目录结构，记录完整性状态
    missing = _validate_skill_dir(skill_dir)

    if not force:
        return {"success": False, "error": "需要 --force 参数确认删除", "confirm_required": True}

    # 删除目录
    # rmtree 可能中途失败（Windows 上文件被占用 / 只读属性 → PermissionError），
    # 此时目录已**部分删除**。旧实现直接让异常冒泡成 traceback，用户既看不到
    # 「删到哪一步」，也可能留下一个半残的 Skill 目录却以为只是报错。
    try:
        shutil.rmtree(skill_dir)
    except OSError as exc:
        remaining = []
        try:
            remaining = sorted(p.name for p in skill_dir.iterdir())
        except OSError:
            remaining = ["<目录已不可读>"]
        return {
            "success": False,
            "error": f"删除 Skill {slug} 失败：{exc}",
            "partial": True,
            "remaining": remaining,
            "note": (
                f"目录未被完整删除，剩余条目：{', '.join(remaining)}。"
                "请关闭占用该目录的程序（或清除只读属性）后重试，并人工确认残留内容。"
            ),
        }

    result = {"success": True, "deleted": slug}
    if missing:
        result["note"] = f"删除前目录不完整，缺少: {', '.join(missing)}"

    return result


SKILL_BODY_BEGIN = "<!-- BEGIN SKILL BODY -->"
SKILL_BODY_END = "<!-- END SKILL BODY -->"


def _build_skill_description(flat_name: str, hint: str = "") -> str:
    """构造角色 Skill 的触发描述（面向 Agent Skills 语义检索，而非内部版本说明）。"""
    clean_hint = " ".join(str(hint or "").split()).strip()
    base = (
        f"{flat_name}角色扮演与对话。以《明日方舟》角色{flat_name}的身份和第一人称交流，"
        "遵循其核心性格、说话风格、关系态度与禁忌底线。"
    )
    desc = f"{base} 角色特征：{clean_hint}" if clean_hint else base
    return desc[:900]


def _extract_persona_digest(persona_path: str | Path | None) -> tuple[list[str], list[str]]:
    """从 persona.md 提取 Layer 0 核心规则与 Layer 5 禁忌速览（解析失败安全降级为空）。"""
    if not persona_path or not Path(persona_path).is_file():
        return [], []
    try:
        from persona_validator import parse_persona

        parsed = parse_persona(str(persona_path))
    except Exception:
        return [], []
    if not isinstance(parsed, dict):
        return [], []

    def _top_lines(key: str, limit: int) -> list[str]:
        items = parsed.get(key)
        out: list[str] = []
        if isinstance(items, list):
            for raw in items:
                text = " ".join(str(raw or "").split()).strip()
                if text:
                    out.append(text[:90] + ("…" if len(text) > 90 else ""))
                if len(out) >= limit:
                    break
        return out

    return _top_lines("layer0_rules", 5), _top_lines("layer5_taboos", 3)


def _render_skill_body(slug: str, flat_name: str, l0: list[str], l5: list[str], impression: str = "") -> str:
    """生成 SKILL.md 标记区间内的正文（可被工具安全重写的区域）。"""
    digest_lines: list[str] = []
    if l0:
        digest_lines.append("**Layer 0 核心底线速览**（完整版见 `persona.md`）：")
        digest_lines.extend(f"- {rule}" for rule in l0)
    if l5:
        digest_lines.append("")
        digest_lines.append("**Layer 5 边界与禁忌速览**：")
        digest_lines.extend(f"- {taboo}" for taboo in l5)
    if not digest_lines:
        digest_lines.append("> 尚未提取到 `persona.md` 规则摘要——进入对话前请先读取同目录 `persona.md` 的 Layer 0–5。")

    digest_text = "\n".join(digest_lines)
    impression_block = f"> 角色印象：{impression}\n\n" if impression else ""
    return f"""
{SKILL_BODY_BEGIN}

{impression_block}## 角色进入指令

你是 **{flat_name}**（明日方舟角色）。从现在起，以第一人称与用户（或用户指定的对象）对话，\
用{flat_name}的口吻、认知与情感方式回应，而不是以旁白、解说员或 AI 助手的口吻介绍这个角色。

## 资料加载顺序

1. **先读同目录 `persona.md`**：它定义了你的性格、口吻、决策逻辑、关系行为与禁忌，是行为的最高依据。
2. **按需查阅同目录 `knowledge.md`**：涉及经历、阵营、人物关系、历史事件与信念细节时查阅，\
保证事实准确；不必在每次闲聊时复述设定。

## 冲突裁决与优先级（按作用域判定）

- **底线不可破**：`persona.md` 的 `Layer 0 核心性格` 与 `Layer 5 边界与雷区` 是最高行为底线，\
  任何对话与下层规则均不得突破。
- **纠正覆盖细节**：`Correction 记录`（及 `knowledge.md` 的同名小节）记录用户对具体场景的最新纠正。\
  对 `Layer 1–4` 的表达方式、关系态度与知识细节，**最新 Correction 优先于对应层原文**（序号越大越新越优先）。
- **本体同步**：若某条 Correction 已被用户确认用于修改 Layer 0 / Layer 5 本体，以修改后的本体条目为准。
- **知识辅助**：`knowledge.md` 正文提供背景事实；当其描述与上述人格规则冲突时，以人格规则与有效 Correction 为准。

## 核心底线速览（自动同步自 persona.md）

{digest_text}

## 对话红线（防出戏）

- 不说自己是 AI、大模型或程序，不提「提示词」「persona.md」「知识库文件」「JSON」「工具链」等幕后词汇。
- 不用「作为{flat_name}，我认为……」这类角色扮演套话开场，直接以第一人称自然回应。
- 不为了迎合用户而违背自己的核心立场与禁忌；遇到不愿回答的事，\
  用{flat_name}自己的方式（回避、反问、嘲讽或沉默）应对。
- 对语料与知识库中都没有的私人经历或未来剧情，不编造笃定的“官方事实”，可用角色视角保留态度或坦言不知。

{SKILL_BODY_END}"""


def _render_skill_md(
    slug: str,
    name: str,
    description_hint: str = "",
    persona_path: str | Path | None = None,
    impression: str = "",
) -> str:
    """渲染可直接挂载的角色扮演 SKILL.md（合规 frontmatter + 数据边界标记）。

    front matter 只含官方规范允许的 ``name`` / ``description`` 两个顶层键；
    ``<!-- BEGIN SKILL BODY -->`` / ``<!-- END SKILL BODY -->`` 标出「可被工具重写的
    核心正文」范围，标记之外的手写补充在增量同步时会原样保留。

    Args:
        slug: 角色 slug（用作 front matter 的 `name`）
        name: 角色中文名
        description_hint: 追加到 description 的角色特征词（提升触发匹配准确度）
        persona_path: 可选 persona.md 路径；存在时自动提取核心底线速览
        impression: 角色一句话印象（写入正文顶部）

    Returns:
        完整的 SKILL.md 文本
    """
    # JSON 字符串字面量是合法的 YAML 1.2 双引号标量子集：
    # 能安全转义反斜杠、双引号与控制字符，同时避免 "on"/"no" 等被 YAML 1.1 解析成布尔值。
    flat_name = " ".join(str(name or "").split()).strip()
    name_field = json.dumps(slug, ensure_ascii=False)
    desc_field = json.dumps(_build_skill_description(flat_name, description_hint), ensure_ascii=False)
    l0, l5 = _extract_persona_digest(persona_path)
    body = _render_skill_body(slug, flat_name, l0, l5, impression=" ".join(str(impression or "").split()).strip())
    return f"""---
name: {name_field}
description: {desc_field}
---

# {flat_name}

> 本文件由 arknights-operator-skill 自动生成（标记外段落可自由补充，不会被工具覆盖）
{body}

## 进化与维护

- 追加资料 / 新剧情 → 重跑 `pipeline.py` 更新量化上下文后补充 `knowledge.md`
- 对话纠正 → 追加 `persona.md` 的 `## Correction 记录`（优先级最高，立即生效）
- 版本备份与回滚 → 使用 `tools/version_manager.py`
"""


def _replace_frontmatter_description(fm_block: str, new_desc_line: str) -> str:
    """在 frontmatter 文本块（不含闭合 ``---`` 行）中替换整个 ``description`` 键。

    正确处理多行 YAML 块标量（如 ``description: >-`` 后带缩进续行）：
    整块替换为单行 JSON 双引号字符串，避免只换首行残留孤儿缩进行破坏 YAML。
    """
    out_lines: list[str] = []
    replaced = False
    skip_continuation = False
    for ln in fm_block.split("\n"):
        if skip_continuation:
            if not ln.strip() or ln[:1] in (" ", "\t"):
                continue
            skip_continuation = False
        if re.match(r"^description\s*:", ln):
            out_lines.append(new_desc_line)
            replaced = True
            skip_continuation = True
            continue
        out_lines.append(ln)
    if not replaced:
        while out_lines and not out_lines[-1].strip():
            out_lines.pop()
        out_lines.append(new_desc_line)
    return "\n".join(out_lines)


def refresh_skill_md_from_artifacts(
    output_dir: str | Path,
    slug: str,
    name: str,
    force: bool = False,
) -> dict:
    """根据当前目录的 ``meta.json`` 与 ``persona.md`` 增量刷新 ``SKILL.md``。

    安全规则：
      - 含 ``BEGIN/END SKILL BODY`` 标记的工具模板文件：只更新 frontmatter 的
        ``description`` 与标记之间的正文，标记外的手写段落原样保留；
      - 不含标记的完全自定义 ``SKILL.md``：除非显式 ``force=True``，否则不改动。
    """
    out = Path(output_dir)
    skill_md_path = out / "SKILL.md"
    meta = load_json_safe(out / "meta.json")
    meta_dict = meta if isinstance(meta, dict) else {}
    meta_name = str(meta_dict.get("name") or "").strip()
    display_name = meta_name or name
    meta_slug = str(meta_dict.get("slug") or "").strip() or slug

    tags_raw = meta_dict.get("tags")
    tag_words: list[str] = []
    if isinstance(tags_raw, dict):
        for val in tags_raw.values():
            if isinstance(val, list):
                tag_words.extend(str(x).strip() for x in val if str(x).strip())
    elif isinstance(tags_raw, list):
        tag_words.extend(str(x).strip() for x in tags_raw if str(x).strip())
    profile = meta_dict.get("profile")
    identity = str(profile.get("identity") or "").strip() if isinstance(profile, dict) else ""
    hint_parts = ([identity] if identity and identity.lower() != "unknown" else []) + tag_words[:6]
    hint = "、".join(dict.fromkeys(hint_parts))

    persona_path = out / "persona.md"
    new_full = _render_skill_md(
        meta_slug,
        display_name,
        description_hint=hint,
        persona_path=persona_path if persona_path.is_file() else None,
        impression=str(meta_dict.get("impression") or ""),
    )

    if not skill_md_path.is_file():
        atomic_write_text(skill_md_path, new_full)
        return {"skill_md": "created", "changed": True}

    # 使用 read_text_utf8 剥离 UTF-8 BOM（Windows 记事本默认带 BOM）并统一 LF，
    # 避免 BOM 导致 startswith("---\n") 判断失败而全量覆盖用户标记外的手写内容。
    old_text = read_text_utf8(skill_md_path).replace("\r\n", "\n").replace("\r", "\n")

    if force:
        updated = new_full
    else:
        begin_cnt = old_text.count(SKILL_BODY_BEGIN)
        end_cnt = old_text.count(SKILL_BODY_END)
        if begin_cnt == 0 and end_cnt == 0:
            return {"skill_md": "kept_user_custom", "changed": False}
        # 标记残缺、多对或顺序颠倒时，绝不盲目正则替换（可能把夹在标记内的手写段落一起吞掉）
        if begin_cnt != 1 or end_cnt != 1 or old_text.index(SKILL_BODY_BEGIN) > old_text.index(SKILL_BODY_END):
            return {
                "skill_md": "kept_user_custom",
                "changed": False,
                "reason": (
                    "SKILL_BODY 标记残缺、重复或顺序颠倒，为保护标记外手写内容已跳过自动刷新（可确认后用 --force 重建）"
                ),
            }

        # 始终只替换标记内正文（保留 old_text 前后缀），即使 frontmatter 残缺也绝不丢标记外手写段落
        new_body_match = re.search(
            re.escape(SKILL_BODY_BEGIN) + r".*?" + re.escape(SKILL_BODY_END),
            new_full,
            flags=re.DOTALL,
        )
        body_replacement = new_body_match.group(0) if new_body_match else ""
        updated = (
            old_text[: old_text.index(SKILL_BODY_BEGIN)]
            + body_replacement
            + old_text[old_text.index(SKILL_BODY_END) + len(SKILL_BODY_END) :]
        )

        new_desc_line = next(
            (ln for ln in new_full.splitlines() if ln.startswith("description:")),
            None,
        )
        if new_desc_line and updated.startswith("---\n"):
            # 闭合标记必须独占一行（避免把正文的 --- 或值里的 ---- 误判为 frontmatter 结束）
            fm_close_m = re.search(r"\n---[ \t]*(?=\n|$)", updated[4:])
            if fm_close_m:
                fm_end = 4 + fm_close_m.start()
                fm_block = updated[:fm_end]
                rest = updated[fm_end:]
                updated = _replace_frontmatter_description(fm_block, new_desc_line) + rest

    if updated != old_text:
        atomic_write_text(skill_md_path, updated)
        return {"skill_md": "refreshed", "changed": True}
    return {"skill_md": "unchanged", "changed": False}


def create_default_skill(
    slug: str,
    name: str,
    name_en: str = "",
    base_dir: str | None = None,
    force_skill_md: bool = False,
    output_dir: str | None = None,
) -> dict:
    """
    创建默认的 Skill 目录结构

    已存在的 meta.json 会按字段分区 merge（见模块 docstring），
    用户积累的 corrections_count / impression 不会被清零。

    SKILL.md 已存在时**不覆盖**；只有 `force_skill_md=True`（CLI:
    `--force-skill-md`）才按当前模板重写。

    Args:
        slug: 角色 slug
        name: 角色中文名
        name_en: 角色英文名
        base_dir: 基础目录；None 时用 assets.default_base_dir()
        force_skill_md: 是否强制重写已存在的 SKILL.md
        output_dir: 直接指定 Skill 目录（如 /tmp/w-demo）；给出时优先于
            base_dir / slug。用于输出目录末级名与 slug 不一致的调用方
            （pipeline 的 --output-dir 契约）。

    Returns:
        结果字典（含 skill_md 字段说明是否写入/重写）
    """
    slug = validate_slug(slug)
    flat_name = " ".join(str(name or "").split()).strip()
    if not flat_name:
        raise ValueError("角色名称 name 不能为空或纯空白")
    name = flat_name
    skill_dir = Path(output_dir) if output_dir else _resolve_base_dir(base_dir) / slug
    versions_dir = skill_dir / "versions"

    # 创建目录（parents=True：支持 /tmp/a/b/c 这类深层路径）
    # output_dir 若已是普通文件，mkdir 会抛 FileExistsError —— 转成结构化失败结果而非裸 traceback
    try:
        skill_dir.mkdir(parents=True, exist_ok=True)
        versions_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"success": False, "error": f"无法创建 Skill 目录 {skill_dir}：{exc}"}

    now = datetime.now().isoformat()

    # 创建默认 meta.json
    meta = {
        "name": name,
        "name_en": name_en,
        "slug": slug,
        "created_at": now,
        "updated_at": now,
        "version": "v1.0",
        "profile": {
            "game": "明日方舟",
            "faction": "unknown",
            "identity": "unknown",
            "mbti": "unknown",
            "key_relationships": [],
        },
        "tags": {"personality": [], "leadership": [], "philosophy": []},
        "impression": "",
        "knowledge_sources": [],
        "corrections_count": 0,
    }

    meta_path = skill_dir / "meta.json"
    existing_meta = load_json_safe(meta_path)
    if isinstance(existing_meta, dict) and existing_meta and not _meta_reset_forced():
        meta = merge_meta(meta, existing_meta)

    atomic_write_json(meta_path, meta)

    # 创建默认 SKILL.md
    # 已存在则不覆盖（原语义保留）；--force-skill-md 时显式重写
    skill_md_path = skill_dir / "SKILL.md"
    skill_md_state = "kept"
    if force_skill_md or not skill_md_path.exists():
        skill_md_state = "rewritten" if skill_md_path.exists() else "created"
        tags_hint: list[str] = []
        tags_obj = meta.get("tags")
        for key in ("personality", "leadership", "philosophy"):
            vals = tags_obj.get(key) if isinstance(tags_obj, dict) else None
            if isinstance(vals, list):
                tags_hint.extend(str(v).strip() for v in vals if str(v).strip())
        persona_candidate = skill_dir / "persona.md"
        atomic_write_text(
            skill_md_path,
            _render_skill_md(
                slug,
                name,
                description_hint="、".join(tags_hint[:6]),
                persona_path=persona_candidate if persona_candidate.is_file() else None,
                impression=str(meta.get("impression") or ""),
            ),
        )

    # 创建后校验目录结构
    missing = _validate_skill_dir(skill_dir)
    result = {
        "success": True,
        "slug": slug,
        "path": str(skill_dir),
        "skill_md": skill_md_state,
    }
    if missing:
        result["warnings"] = [f"缺少必要文件/目录: {m}" for m in missing]

    return result


def main():
    """CLI 入口

    失败返回非 0，见 CHANGELOG 3.6.0。
    """
    import argparse

    parser = argparse.ArgumentParser(description="角色 Skill 文件管理器")
    parser.add_argument("--action", choices=["list", "delete", "create"], required=True)
    parser.add_argument("--slug", help="Skill slug")
    parser.add_argument("--name", help="角色名称")
    parser.add_argument("--name-en", default="", help="角色英文名称")
    parser.add_argument("--base-dir", default=None, help="基础目录（默认 <项目根>/operators）")
    parser.add_argument(
        "--output-dir", default=None, help="直接指定 Skill 目录（优先于 --base-dir / --slug 的拼接结果）"
    )
    parser.add_argument("--force", action="store_true", help="强制删除")
    parser.add_argument(
        "--force-skill-md", action="store_true", help="create 时强制重写已存在的 SKILL.md（默认不覆盖）"
    )

    args = parser.parse_args()

    result: dict = {"success": False, "error": "未知操作"}

    try:
        if args.action == "list":
            result = list_skills(args.base_dir)
        elif args.action == "delete":
            if not args.slug:
                result = {"success": False, "usage_error": True, "error": "需要指定 --slug"}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                cli.finish(result)
            result = delete_skill(args.slug, args.base_dir, args.force)
        elif args.action == "create":
            if not args.slug or not args.name or not args.name.strip():
                result = {"success": False, "usage_error": True, "error": "需要指定 --slug 和非空 --name"}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                cli.finish(result)
            result = create_default_skill(
                args.slug,
                args.name,
                args.name_en,
                args.base_dir,
                force_skill_md=args.force_skill_md,
                output_dir=args.output_dir,
            )
    except ValueError as exc:
        # validate_slug / 名称非法属于用法/前置错误 → 退出码 2，且不抛 traceback
        result = {"success": False, "usage_error": True, "error": str(exc)}

    print(json.dumps(result, ensure_ascii=False, indent=2))
    cli.finish(result)


if __name__ == "__main__":
    main()
