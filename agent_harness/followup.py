"""Recognize follow-ups that omit the previous business topic."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from unicodedata import normalize


CLOCK = r"(?P<clock>\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?|零点|午夜)"
DATE = re.compile(
    rf"(?:(?P<iso>\d{{4}}-\d{{2}}-\d{{2}})|"
    rf"(?:(?P<year>\d{{4}})\s*年\s*)?(?P<month>\d{{1,2}})\s*月\s*(?P<day>\d{{1,2}})\s*[日号])(?:[ T]*{CLOCK})?"
)
EFFECTIVE_AFTER = re.compile(r"(?:新规|新版|新标准)?生效(?:之|以)?后")
SAME_TIME = re.compile(r"同一(?:个)?(?:时刻|时间|时点)|还是那个(?:时间|时点)")
RELATIVE = re.compile(r"(?:(?:就)?按)?(今天|昨天|明天)")
FILLERS = re.compile(
    r"那|再查|查一下|查询|看看|换到|切到|改查|项目|这次|同一个|同一|"
    r"北京时间|当时|时|的|额度|上限|限额|标准|口径|规则|是多少|多少|怎么算|怎么报|"
    r"[，,。.!！？?、:：\s]|呢|吧|吗"
)


@dataclass(frozen=True)
class Followup:
    requested_date: str | None
    date_error: bool
    after_effective: bool
    same_time: bool


def recognize(question, project_names, previous_family, requested_at, topic_terms=(), *, subsidy_demo=False):
    text = normalize("NFKC", question)
    dates = list(DATE.finditer(text))
    relatives = RELATIVE.findall(text)
    after_effective = bool(EFFECTIVE_AFTER.search(text))
    same_time = bool(SAME_TIME.search(text))
    if topic_terms and not (
        dates
        or relatives
        or after_effective
        or same_time
        or text.startswith(("那", "再查", "换到", "切到", "改查", "同一"))
    ):
        return None
    remainder = DATE.sub("", text)
    remainder = EFFECTIVE_AFTER.sub("", remainder)
    remainder = SAME_TIME.sub("", remainder)
    remainder = RELATIVE.sub("", remainder)
    for term in sorted((*project_names, *topic_terms), key=len, reverse=True):
        remainder = remainder.replace(term, "")
    if subsidy_demo and previous_family == "kit":
        remainder = (
            remainder.replace("普通场次", "")
            .replace("加急场次", "")
            .replace("场次", "")
        )
    elif subsidy_demo and previous_family == "meal":
        remainder = remainder.replace("正式驻场员工", "").replace("志愿者", "")
    if not re.search(r"\w", text) or FILLERS.sub("", remainder):
        return None

    caller = datetime.fromisoformat(requested_at)
    if len(dates) + len(relatives) > 1:
        return Followup(None, True, after_effective, same_time)
    if relatives:
        shift = {"今天": 0, "昨天": -1, "明天": 1}[relatives[0]]
        at = (caller + timedelta(days=shift)).isoformat(timespec="microseconds")
        return Followup(at, False, after_effective, same_time)
    if not dates:
        return Followup(None, False, after_effective, same_time)

    match = dates[0]
    try:
        if iso := match["iso"]:
            day = datetime.fromisoformat(iso).date()
        else:
            day = caller.date().replace(
                year=int(match["year"] or caller.year),
                month=int(match["month"]),
                day=int(match["day"]),
            )
        clock = match["clock"]
        if clock is None and day == caller.date():
            at = caller
        else:
            time_text = "00:00" if clock in (None, "零点", "午夜") else clock
            if len(time_text.split(":")[0]) == 1:
                time_text = "0" + time_text
            at = datetime.fromisoformat(f"{day}T{time_text}")
            at = (
                at.astimezone(caller.tzinfo)
                if at.tzinfo
                else at.replace(tzinfo=caller.tzinfo)
            )
    except ValueError:
        return Followup(None, True, after_effective, same_time)
    return Followup(
        at.isoformat(timespec="microseconds"), False, after_effective, same_time
    )
