"""Vocabulary and routing for the optional subsidy demonstration pack."""

import re

from .followup import recognize


TOPICS = {
    "meal": ("午餐", "午饭"),
    "ride": ("夜间返程", "打车", "打一辆车", "出租车", "拼车", "网约车"),
    "kit": ("现场物料", "物料", "采购上限", "每场能报多少"),
    "print": ("印刷", "取件"),
}
LABELS = {
    "meal": "正式驻场员工午餐",
    "ride": "收场后夜间返程",
    "kit": "普通场次现场物料",
    "print": "城区自提的普通印刷订单加急取件费",
}
UNITS = {"meal": "人/日", "ride": "车", "kit": "场", "print": "单"}
SPECIAL_SCOPES = {
    "meal": ("志愿者", "志愿者 临时协助 志工 午餐"),
    "kit": ("加急", "加急 特批 临时采购 现场物料"),
}
RECEIPT_EXPENSE = re.compile(r"餐费|午餐|午饭|交通(?:费|报销)?|路费|车费")
RECEIPT_OTHER_EXPENSE = re.compile(r"住宿|物料|印刷|寄送|预付")
RECEIPT_EXCEPTION = re.compile(
    r"遗失|丢了|丢失|找不到|没有|没(?:有)?收到|补开|补办|补交|代替|替代|截图|还能报|能否不|可以不"
)
RECEIPT_ROUTINE = re.compile(r"上传|附件|传到|纸本|纸质|受理编号|提交|留下")
AMOUNT = re.compile(r"(?:最高|上限(?:改为)?|改为)\s*(\d+)\s*元")
MENTIONED_AMOUNT = re.compile(r"(?<![\d.])(\d+)\s*元")
PROPOSAL_LANGUAGE = re.compile(r"建议|提议|待议|拟议|讨论|听说|未签发|未获批准")
START = re.compile(r"(?:自\s*)?(\d+)\s*月\s*(\d+)\s*日\s*(\d{1,2}):(\d{2})\s*起")
REPLACES = re.compile(r"替代\s*([A-Z]\d+#[a-z]+)")


def handles(question, prior, names, at):
    if "电子回执" in question:
        return True
    asks_limit = re.search(r"多少|上限|额度|限额|封顶|金额|能报|报销|怎么算|元|块钱", question)
    if asks_limit and any(alias in question for aliases in TOPICS.values() for alias in aliases):
        return True
    return bool(prior and prior.get("family") in TOPICS and "query" not in prior
                and recognize(question, names, prior["family"], at, subsidy_demo=True))
