"""Authority of a source within its authorized project and date."""

SOURCE_LEVELS = {
    "sop": (4, "正式规则"),
    "policy": (4, "正式规则"),
    "minutes": (3, "会议纪要"),
    "chat": (2, "群聊讨论"),
    "case": (1, "历史案例"),
    "archived": (0, "作废或归档"),
    "feishu_baseline": (0, "飞书原文快照"),
}
SIGNED_SOURCES = ("sop", "policy")


def source_authority(source_type):
    level, label = SOURCE_LEVELS.get(source_type, (0, "未签发材料"))
    return {"source_weight": level, "source_label": label}
