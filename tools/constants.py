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

# 已知的时期列表（按时序排列）
# 注意：一次「只插入、不改已有项相对序」的扩展（H-5）。
#   - 既有 3 项 early → babel → resurrected 的相对顺序保持不变；
#   - 新增 integration（整合运动）、chernobog（切尔诺伯格）、rhodes（罗德岛）。
# PHASE_LABEL_MAP 早就能产出 6 个 id，此前 PHASE_ORDER 只有 3 项，
# 导致时期排序失真、关系演变方向可能反。
PHASE_ORDER: list[str] = [
    "early",
    "integration",
    "chernobog",
    "babel",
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
CHAPTER_PHASE_MAP: dict[str, str] = {
    "第0章": "early",
    "第1章": "early",
    "第2章": "early",
    "第3章": "early",
    "第4章": "early",
    "第5章": "early",
    "第6章": "early",
    "第7章": "early",
    "第8章": "babel",
    "第9章": "babel",
    "第10章": "resurrected",
    "第11章": "resurrected",
    "第12章": "resurrected",
    "第13章": "resurrected",
    "第14章": "resurrected",
    "BB-": "babel",
    "LT-": "resurrected",
    "H10-": "resurrected",
    "H11-": "resurrected",
    "H12-": "resurrected",
    "H14-": "resurrected",
    "DM-": "babel",
    "WD-": "early",
    "CC-": "unknown",
}

# 活动名称 → 时期
ACTIVITY_PHASE_MAP: dict[str, str] = {
    "巴别塔": "babel",
    "慈悲灯塔": "resurrected",
    "伦蒂尼姆": "resurrected",
    "生于黑夜": "babel",
    "切尔诺伯格": "early",
    "遗尘漫步": "early",
}

# PRTS 分类标签 → 时期
FACTION_CATEGORY_PHASE: dict[str, str] = {
    "属于巴别塔的干员": "babel",
    "属于罗德岛的干员": "resurrected",
    "属于整合运动的干员": "early",
    "属于卡兹戴尔的干员": "early",
    "属于维多利亚的干员": "resurrected",
    "属于拉特兰的干员": "early",
    "属于莱塔尼亚的干员": "early",
    "属于乌萨斯的干员": "early",
    "属于炎国的干员": "early",
    "属于汐斯塔的干员": "early",
}

# 内容聚类关键词 — 用于 fallback 推断
# 时期标记分两层（v3.7.0）：
#   - STRONG：只在特定时期成立的专有名词/事件，单条台词命中即可作为行级证据
#   - WEAK：泰拉世界通用词汇（佣兵、战场、感染者…），全时期都可能出现，
#     只允许参与「整份语料」的聚类倾向判断，不能给单条台词定性
# 旧版把两层混在一个表里按等权计票，导致 W 的 38 条语音因为「佣兵」「战场」
# 「行动」被判成 early —— 这些词在她的任何时期都会出现，等于没有证据。
PHASE_STRONG_MARKERS: dict[str, list[str]] = {
    "early": ["切尔诺伯格", "塔露拉", "整合运动"],
    "babel": ["巴别塔", "特蕾西娅", "特雷西斯", "王旗", "摄政王", "和平协议", "卡兹戴尔内战"],
    "resurrected": ["伦蒂尼姆", "飞空艇", "黑冠", "赦罪师", "飞地"],
}

PHASE_WEAK_MARKERS: dict[str, list[str]] = {
    "early": ["天灾", "矿石病", "感染者", "佣兵", "雇佣兵", "战场", "撤退", "行动"],
    "babel": ["卡兹戴尔", "内战", "萨卡兹", "正统"],
    "resurrected": ["巫术", "复活", "城防", "维多利亚"],
}

# 兼容旧接口：下游（聚类、活动名判断）仍读 CLUSTER_KEYWORDS。
# 顺序为「强标记 + 弱标记」，语义上等价于旧表的并集。
CLUSTER_KEYWORDS: dict[str, list[str]] = {
    phase: PHASE_STRONG_MARKERS.get(phase, []) + PHASE_WEAK_MARKERS.get(phase, [])
    for phase in ("early", "babel", "resurrected")
}

# 干员页面名 → 语音行默认时期（快速路径 / 离线缓存）
# 新增角色时无需手动添加 — phase_inferrer 会从 PRTS 分类标签自动推断
OPERATOR_DEFAULT_PHASE: dict[str, str] = {
    "魔王": "resurrected",
    # PRTS 分类：属于巴别塔的干员（与 phase_inferrer 的自动推断结论一致）
    "W": "babel",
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
    "confront": ["战斗", "敌", "进攻", "撤退", "交战", "对峙", "冲突", "攻击", "防线"],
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

# slug 格式验证正则：仅允许小写字母、数字和连字符
SLUG_RE: re.Pattern[str] = re.compile(r"^[a-z0-9][-a-z0-9]*$")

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
SCRIPT_DIALOGUE_RE: re.Pattern[str] = re.compile(
    r'\[name="([^"]+)"\]([\s\S]*?)(?=\[name=|\[dialog\]|\[Decision\]|\[HEADER\]|\[Blocker\]|\[stopmusic\]|\[playMusic\]|$)',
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


class _AnnotatedLineRequired(TypedDict):
    """AnnotatedLine 必填字段"""

    id: str
    text: str
    source: str


class AnnotatedLine(_AnnotatedLineRequired, total=False):
    """语境化标注行 — context.json 的核心数据单元

    必填字段:
        id: 行标识符（如 "V001", "S001", "A001"）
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
