"""Deterministic rule lookup over authorized, effective clauses."""

import json
import re

from .evidence import mentioned
from .source_authority import SIGNED_SOURCES


QUESTION_WORDS = re.compile(
    r"这个活动|这个项目|这个|项目|规则|规定|现行|当前|最新|请问|请查|"
    r"分别|各自|有什么|什么|区别|差异|比较|对比|改了吗|变了吗|有变化吗|怎么|如何|是否|是什么"
)
CHANGE = re.compile(r"改了|变了|有变化|变更|调整过|改过")


def matches(h, question, rows):
    from .harness import tokens

    for space in h.m["spaces"].values():
        question = question.replace(space["name"], " ")
    query = QUESTION_WORDS.sub(" ", question)
    terms = set(tokens(query))
    ranked = []
    for row in rows:
        if row["source_type"] not in SIGNED_SOURCES:
            continue
        subject = row["family"]
        exact = len(subject) >= 2 and subject.casefold() in question.casefold()
        hits = terms.intersection(tokens(subject + " " + row["body"]))
        if exact or len(hits) >= 2 or any(len(t) >= 2 and t in query.strip().split() for t in hits):
            ranked.append(((exact, len(hits)), row))
    top = max((score for score, _ in ranked), default=None)
    return [row for score, row in ranked if score == top]


def extract_answer(h, trace, answer, pools, query, at, group_refs):
    from .hybrid import _conflict, _lineage, _log_evidence

    selected, lines = [], []
    families = set()
    if query.strip(" 。.!！？?") in {space["name"] for space in h.m["spaces"].values()}:
        return answer("clarify", "请补充要查询的事项。")
    for project, rows, scope, params in pools:
        # In a comparison each side needs its own project evidence.
        pool = [r for r in rows if len(pools) == 1 or r["space"] == project]
        hits = matches(h, query, pool)
        trace.log("retrieve", method="scoped_extractive", project=project,
                  candidates=[dict(ref=r["ref"], space=r["space"]) for r in hits])
        if not hits:
            return answer("need_evidence", "所问事项缺少可核验的有效规则。")
        topics = {r["family"] for r in hits}
        if len(topics) != 1:
            return answer("clarify", "有多项相关规则，请补充要查询的具体事项。")
        family = topics.pop()
        peers = [r for r in pool if r["family"] == family and r["source_type"] in SIGNED_SOURCES]
        eligible = [r for r in peers if all(mentioned(v, query) for v in json.loads(r["conditions"]).values())]
        if not eligible:
            return answer("clarify", "请补充所问规则的适用条件。")
        for row in eligible:
            conflict = _conflict(h, trace, answer, project, row, eligible)
            if conflict:
                return conflict
        # Do not silently pick one version or apply a conditional exception by default.
        if len({r["body"] for r in eligible}) > 1 or (
                len(eligible) < len(peers) and any(not json.loads(r["conditions"]) for r in eligible)):
            return answer("need_evidence", "存在多条相关依据，暂时无法确定适用口径。",
                          [r["ref"] for r in peers], family=family)
        row = eligible[0]
        families.add(family)
        selected.append(row)
        label = h.m["spaces"][project]["name"]
        line = f"【{label}】{row['body']}（{row['ref']}）"
        if CHANGE.search(query):
            chain = _lineage(h, scope, params, row, at, group_refs)
            if chain:
                line += f" 自 {row['valid_from'][:16].replace('T', ' ')} 起替代 {chain[0]['ref']}。"
            else:
                line += " 当前可读记录缺少前一版本，无法确认是否发生过变更。"
        lines.append(line)
    if len(families) != 1:
        return answer("need_evidence", "各项目取到的依据属于不同事项，无法确认可比较的口径。")
    family = families.pop()
    refs = [r["ref"] for r in selected]
    _log_evidence(trace, selected)
    trace.data["continuation"]["family"] = family
    return answer("answer", "\n".join(lines), refs, family=family, decisive_citations=refs,
                  renderer="verified_signed_source")
