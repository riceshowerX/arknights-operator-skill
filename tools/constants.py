#!/usr/bin/env python3
"""
共享常量模块 —— 所有工具的领域知识常量统一来源

将原本分散在 context_annotator.py、phase_inferrer.py、story_extractor.py、
speech_act_analyzer.py、temporal_slicer.py 中的重复常量集中管理。

用法：
    from constants import PHASE_ORDER, PHASE_PATTERNS, PHASE_KEYWORDS, ...
"""

import re

# ──────────────────────────────────────────────
# 时期相关常量
# ──────────────────────────────────────────────

# 已知的时期列表（按**剧情时序**排列）
#
# v3.8.0 修正：旧顺序把 integration（整合运动）与 chernobog（切尔诺伯格）
# 排在 babel（巴别塔）之前，与剧情相反 —— 卡兹戴尔内战/巴别塔时期（约 1080s–1090s）
# 早于切尔诺伯格事件与整合运动（1096–1097），后者又早于维多利亚篇（1098）。
# 时期顺序错会导致 compute_relation_trajectories 把关系演变方向判反。
#
#   early        无更细线索的早期（卡兹戴尔战乱前 / 章节映射缺失时的兜底）
#   babel        巴别塔时期（特蕾西娅在世、卡兹戴尔内战）
#   integration  整合运动时期（1096–1097，龙门/切城外围冲突，塔露拉麾下）
#   chernobog    切尔诺伯格核心事件（主线 0–3、7–8 章：切城事件与怒号光明决战）
#   resurrected  维多利亚篇（1098，主线 9 章风暴瞭望及以后伦蒂尼姆篇）
#   rhodes       罗德岛现时（主线之后的角色当前状态）
PHASE_ORDER: list[str] = [
    "early",
    "babel",
    "integration",
    "chernobog",
    "resurrected",
    "rhodes",
]

# 时期 → 时序索引（排序用）
# 消费方一律使用 PHASE_SORT_INDEX.get(phase, len(PHASE_SORT_INDEX))，
# 避免 list.index() 在遇到未知时期时抛 ValueError。
PHASE_SORT_INDEX: dict[str, int] = {phase: idx for idx, phase in enumerate(PHASE_ORDER)}

# 置信度字符串 → 关系强度数值映射
# 供 data_injector 等消费方把 relationship_graph 的 confidence 字段转成可读强度使用。
CONFIDENCE_TO_STRENGTH: dict[str, float] = {
    "high": 0.9,
    "medium": 0.6,
    "low": 0.3,
}

# 中文时期标签 → 规范化英文 id 映射
# 用于从 knowledge.md 的 timeline 标题（如 "### 893-898 早期"）生成标准化 id
# 确保 context.json 的 timeline[].id 与 annotated_lines[].context.phase 一致
PHASE_LABEL_MAP: dict[str, str] = {
    "早期": "early",
    "巴别塔": "babel",
    "巴别塔时期": "babel",
    "复活后": "resurrected",
    "复活": "resurrected",
    "复活时期": "resurrected",
    "伦蒂尼姆": "resurrected",
    "伦蒂尼姆时期": "resurrected",
    # 角色个人时间线中的非标准时期（保留为有效 id，不映射到 PHASE_ORDER）
    "整合运动": "integration",
    "整合运动时期": "integration",
    "罗德岛": "rhodes",
    "罗德岛时期": "rhodes",
    "切尔诺伯格": "chernobog",
    "切尔诺伯格时期": "chernobog",
}

# 内容精确匹配（正则）— 优先级最高
PHASE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"魔王.{0,10}(?:卡兹戴尔|回归|归来)"), "babel"),
    (re.compile(r"(?:复活|苏醒|重获).{0,10}(?:身体|力量|记忆)"), "resurrected"),
]

# 内容关键词匹配 — 次优先
PHASE_KEYWORDS: dict[str, list[str]] = {
    "babel": ["巴别塔", "内战", "卡兹戴尔重建", "和平协议", "卡兹戴尔的和平"],
    "resurrected": ["黑冠", "赦罪师", "巫术"],
}


# 章节代码快速映射
#
# 修复说明：
# - 第 8 章《怒号光明》主线现场仍在切尔诺伯格（原表误写为巴别塔往事），归入 chernobog；
# - 第 9 章《风暴瞭望》开启维多利亚篇，归入 resurrected（原表误写为 babel）；
# - 移除 "CC-" -> "unknown"（危机合约不是剧情章节，且 "unknown" 会阻断后续活动/场景兜底）；
# - 移除 "LT-" / "WD-" 硬编码：PRTS 实测 LT-1 是 {{消歧义页}}，WD-/LT- 跨多个不相关故事，
#   写死时期会整批标错，交给活动元数据与内容证据判断；
# - 所有「第N章」与关卡数字代码统一由 chapter_number_to_phase() 生成，杜绝多份表互相矛盾。
def chapter_number_to_phase(ch_num: int) -> str:
    """主线章节号 → 规范时期（唯一映射真源）"""
    if ch_num <= 3:
        return "chernobog"
    if ch_num <= 6:
        return "integration"
    if ch_num <= 8:
        return "chernobog"
    return "resurrected"


CHAPTER_PHASE_MAP: dict[str, str] = {
    **{f"第{i}章": chapter_number_to_phase(i) for i in range(0, 15)},
    "BB-": "babel",
    "DM-": "babel",
    **{f"H{i}-": chapter_number_to_phase(i) for i in (10, 11, 12, 13, 14)},
}


def chapter_code_to_phase(chapter: str) -> str | None:
    """从章节标题或关卡代码解析时期（不返回 ``unknown``，未识别返回 ``None`` 以便调用方继续兜底）。

    支持：
    - 中文「第N章」（含「第8章」「第八章」暂不支持汉字数字，阿拉伯数字均可）；
    - 数字主线代码 ``7-10``、``10-1``（位于行首或空白/括号之后，避免误吃年份 ``1096-1097``）；
    - 高难代码 ``H13-1``（统一按主线章节号映射，不再漏 H13）；
    - 活动前缀 ``BB-`` / ``DM-``（见 CHAPTER_PHASE_MAP，仅认非 unknown 值）。
    """
    if not isinstance(chapter, str) or not chapter.strip():
        return None
    text = chapter.strip()

    m_cn = re.search(r"第(\d{1,2})章", text)
    if m_cn:
        return chapter_number_to_phase(int(m_cn.group(1)))

    m_num = re.search(r"(?:^|[\s（(])(\d{1,2})-\d+", text)
    if m_num:
        return chapter_number_to_phase(int(m_num.group(1)))

    m_hard = re.search(r"(?:^|[\s（(])H(\d{1,2})-\d+", text, re.IGNORECASE)
    if m_hard:
        return chapter_number_to_phase(int(m_hard.group(1)))

    for ch_key, phase in CHAPTER_PHASE_MAP.items():
        if phase and phase != "unknown" and ch_key in text:
            return phase
    return None


# 活动名称 → 时期
ACTIVITY_PHASE_MAP: dict[str, str] = {
    "巴别塔": "babel",
    "慈悲灯塔": "resurrected",
    "伦蒂尼姆": "resurrected",
    "生于黑夜": "babel",
    "切尔诺伯格": "chernobog",
    "遗尘漫步": "early",
}

# PRTS 分类标签 → 时期
#
# 只保留真正标注「时期/阵营」的分类。旧表把拉特兰、莱塔尼亚、乌萨斯、炎国、
# 汐斯塔这些**地区**也塞成 early —— 出身地不是时期，会让任何非核心阵营干员
# 都被判成早期。地区信息交给 operator_data.faction + FACTION_PHASE_MAP 处理。
FACTION_CATEGORY_PHASE: dict[str, str] = {
    "属于巴别塔的干员": "babel",
    "属于罗德岛的干员": "rhodes",
    "属于整合运动的干员": "integration",
    "属于维多利亚的干员": "resurrected",
}

# 内容聚类关键词 — 用于 fallback 推断
# 时期标记分两层（v3.7.0）：
#   - STRONG：只在特定时期成立的专有名词/事件，单条台词命中即可作为行级证据
#   - WEAK：泰拉世界通用词汇（佣兵、战场、感染者…），全时期都可能出现，
#     只允许参与「整份语料」的聚类倾向判断，不能给单条台词定性
# 旧版把两层混在一个表里按等权计票，导致 W 的 38 条语音因为「佣兵」「战场」
# 「行动」被判成 early —— 这些词在她的任何时期都会出现，等于没有证据。
PHASE_STRONG_MARKERS: dict[str, list[str]] = {
    "early": [],
    "babel": ["巴别塔", "特蕾西娅", "特雷西斯", "王旗", "摄政王", "和平协议", "卡兹戴尔内战", "殿下"],
    "integration": ["整合运动", "塔露拉"],
    "chernobog": ["切尔诺伯格", "切尔诺伯格事件"],
    "resurrected": ["伦蒂尼姆", "飞空艇", "黑冠", "赦罪师", "飞地"],
    "rhodes": [],
}

# 时间线线索（**履历定位**用，不是归属证据）
#
# 与 PHASE_STRONG_MARKERS 的区别：这里允许出现「罗德岛」这类**任职地点**——
# 几乎每份干员档案都会提到罗德岛，如果把它当归属标记，所有角色都会被判成
# rhodes。它只能用来回答「这个角色在履历里经过哪些时期、最后停在哪里」。
PHASE_TIMELINE_CUES: dict[str, list[str]] = {
    "early": [],
    # 「卡兹戴尔」「内战」单独出现也记为履历线索：萨卡兹角色的档案几乎都会
    # 回溯内战，这是他们人格的起源期，不是现时归属（现时仍要靠现时锚点/阵营）。
    "babel": [
        "巴别塔",
        "特蕾西娅",
        "特雷西斯",
        "殿下",
        "摄政王",
        "王旗",
        "和平协议",
        "卡兹戴尔内战",
        "内战",
        "卡兹戴尔",
    ],
    "integration": ["整合运动", "塔露拉"],
    "chernobog": ["切尔诺伯格"],
    "resurrected": ["伦蒂尼姆", "飞空艇", "黑冠", "赦罪师", "飞地", "维多利亚"],
    "rhodes": ["罗德岛", "本舰"],
}

# 现时锚点：出现这些词说明那句在描述「角色当前状态」，
# 可用它把主时期定位到该句提到的时期（W 的「并持续至今」即此类）。
CURRENT_PHASE_CUES: list[str] = [
    "至今",
    "如今",
    "目前",
    "现在",
    "当前",
    "持续至今",
    "一直",
    "已加入",
    "现任",
]

PHASE_WEAK_MARKERS: dict[str, list[str]] = {
    "early": ["天灾", "矿石病", "感染者", "佣兵", "雇佣兵", "战场", "撤退", "行动"],
    "babel": ["卡兹戴尔", "内战", "萨卡兹", "正统"],
    "resurrected": ["巫术", "复活", "城防", "维多利亚"],
}

# 兼容旧接口：下游（聚类、活动名判断）仍读 CLUSTER_KEYWORDS。
# 顺序为「强标记 + 弱标记」，语义上等价于旧表的并集。
CLUSTER_KEYWORDS: dict[str, list[str]] = {
    phase: PHASE_STRONG_MARKERS.get(phase, []) + PHASE_WEAK_MARKERS.get(phase, []) for phase in PHASE_ORDER
}

# 干员页面名 → 语音行默认时期（快速路径 / 离线缓存）
# 新增角色时无需手动添加 — phase_inferrer 会从 PRTS 分类标签自动推断
OPERATOR_DEFAULT_PHASE: dict[str, str] = {
    "魔王": "resurrected",
    # W 的履历是 babel→integration→chernobog→rhodes，现时停在「与罗德岛合作至今」，
    # 所以默认时期取 rhodes；babel 归在档案时间线里，不再当默认值。
    "W": "rhodes",
}

# ──────────────────────────────────────────────
# 语音行相关常量
# ──────────────────────────────────────────────

# 语音标题 → 对话对象
VOICE_INTERLOCUTOR_MAP: dict[str, str | None] = {
    "信赖触摸": "博士",
    "晋升后交谈1": "博士",
    "晋升后交谈2": "博士",
    "精二晋升后交谈": "博士",
    "任命助理": "博士",
    "4星结束": None,
    "3星结束": None,
}

# 语音标题 → 场景类型（按特异性从高到低排列）
VOICE_SITUATION_MAP: list[tuple[str, str]] = [
    ("信赖触摸", "comfort"),
    ("信赖", "comfort"),
    ("战斗开始", "confront"),
    ("战斗失败", "confront"),
    ("精二晋升后交谈", "casual"),
    ("晋升后交谈", "casual"),
    ("晋升", "casual"),
    ("助理", "casual"),
    ("交谈", "casual"),
    ("进驻", "casual"),
    ("编入", "casual"),
    ("精英化", "casual"),
]

# ──────────────────────────────────────────────
# 话语行为类型标签
# ──────────────────────────────────────────────

ACT_TYPE_LABELS: dict[str, str] = {
    "invite": "邀请/请求",
    "evade": "回避/转移",
    "question": "提问/反问",
    "commit": "承诺/表态",
    "comfort": "宽慰/安抚",
    "restrain": "克制/隐忍",
    "presence": "存在表达",
    "directive": "命令/指令",
    "threat": "威胁/挑衅",
}

# 旧类型到新类型的映射（向后兼容）
ACT_TYPE_ALIASES: dict[str, str] = {
    "console": "comfort",
    "soothe": "comfort",
    "affirm_presence": "presence",
    "promise_remember": "presence",
    "farewell": "presence",
}

# ──────────────────────────────────────────────
# 场景类型关键词
# ──────────────────────────────────────────────

SITUATION_KEYWORDS: dict[str, list[str]] = {
    "confront": ["战斗", "敌人", "进攻", "撤退", "交战", "对峙", "冲突", "攻击", "防线"],
    "comfort": ["安慰", "不必", "没关系", "不是你的错", "不要紧", "已经足够"],
    "decide": ["决定", "必须", "只能如此", "没有选择", "别无选择", "这是我的选择"],
    "reminisce": ["回忆", "过去", "曾经", "记得", "那时候", "还记得", "从前"],
    "command": ["命令", "执行", "立刻", "全员", "出发", "集合"],
}

# ──────────────────────────────────────────────
# PRTS API 常量
# ──────────────────────────────────────────────

PRTS_API_URL: str = "https://prts.wiki/api.php"
PRTS_USER_AGENT: str = "arknights-operator-skill/2.0"
PRTS_REQUEST_TIMEOUT: int = 30  # PRTS Wiki 不稳定，需要更长超时
PRTS_REQUEST_INTERVAL: float = 0.3  # 最小请求间隔（秒），适度放宽以提高效率

# ──────────────────────────────────────────────
# 安全相关
# ──────────────────────────────────────────────

# slug 格式验证正则：仅允许小写字母、数字和连字符，且首字符非连字符
# SLUG_PATTERN 同时供 context.schema.json 对齐校验（test_schema_parity 锁定一致性）
SLUG_PATTERN: str = r"^[a-z0-9][-a-z0-9]*$"
SLUG_RE: re.Pattern[str] = re.compile(SLUG_PATTERN)

# 正则复杂度限制（防止 ReDoS）
MAX_REGEX_LENGTH: int = 500
MAX_REGEX_REPETITION_NESTING: int = 3

# ──────────────────────────────────────────────
# 剧情提取相关正则
# ──────────────────────────────────────────────

# 场景标题正则（wikitext 中 === 标题 === 或 == 标题 ==）
SCENE_HEADER_RE: re.Pattern[str] = re.compile(r"^={2,4}\s*(.+?)\s*={2,4}", re.MULTILINE)

# Wikitext 对话行正则（'''角色名'''：台词）
WIKITEXT_DIALOGUE_RE: re.Pattern[str] = re.compile(
    r"""[''\u2018\u2019]{2,3}(.+?)[''\u2018\u2019]{2,3}[：:]\s*(.+?)(?:\n|$)"""
)

# 剧情模拟器脚本格式正则：[name="角色名"]对话内容
# lookahead 覆盖任意带参数的脚本指令（如 [Blocker(a=1,...)]、[playMusic(intro=...)]、
# [Decision(options=...)]、[Dialog]、[Character(...)]，大小写不敏感首字母均可）以及场景标题，
# 避免旁白/指令被吞进上一句台词；同时允许遇到下一个 [name=" 时截断。
SCRIPT_DIALOGUE_RE: re.Pattern[str] = re.compile(
    r'\[name="([^"]*)"\]([\s\S]*?)(?=\[name=|\[/?[A-Za-z][A-Za-z0-9_]*(?:\(|\])|\n={2,}|\n\s*\}\}|\n\s*\{\{|\Z)',
    re.DOTALL,
)

# 脚本控制指令正则（需要过滤掉）
SCRIPT_CONTROL_RE: re.Pattern[str] = re.compile(
    r"\[PlayMusic[^\]]*\]|\[StopMusic[^\]]*\]"
    r"|\[soundchannel[^\]]*\]|\[SoundChannel[^\]]*\]"
    r"|\[delay[^\]]*\]|\[Delay[^\]]*\]"
)

# 时间线正则（从 knowledge.md 提取）
TIMELINE_RE: re.Pattern[str] = re.compile(r"###\s*(\d{3,4})\s*[-–—]\s*(\d{3,4})\s*(.+)")

# ──────────────────────────────────────────────
# 核心类型定义
# ──────────────────────────────────────────────

from typing import Any, TypedDict


class _LineContextRequired(TypedDict):
    """AnnotatedLine.context 必填字段"""

    phase: str


class LineContext(_LineContextRequired, total=False):
    """语境化标注行的上下文信息

    必填: phase
    可选: scene, interlocutor, preceding_event, situation_type
    """

    scene: str
    interlocutor: str | None
    preceding_event: str
    situation_type: str
    phase_source: str
    phase_confidence: str
    phase_scope: str


class _AnnotatedLineRequired(TypedDict):
    """AnnotatedLine 必填字段"""

    id: str
    text: str
    source: str


class AnnotatedLine(_AnnotatedLineRequired, total=False):
    """语境化标注行 — context.json 的核心数据单元

    必填字段:
        id: 行标识符（从 0 起编号，如 "V000", "S000", "A000"）
        text: 文本内容
        source: 来源类型（"voice" / "story" / "archive"）

    可选字段:
        source_detail: 来源详情
        context: 上下文信息
        narration: 旁白/描述文本列表
        speech_acts: 话语行为标签（由 speech_act_analyzer 填充）
        emotion: 情感标注（由情感分析填充）
    """

    source_detail: str
    context: LineContext
    narration: list[str]
    speech_acts: list[dict[str, Any]]
    emotion: dict[str, Any]
