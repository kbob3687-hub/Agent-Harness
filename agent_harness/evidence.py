"""Validate and render evidence according to what each conclusion is used for."""

from collections import defaultdict
import json
import re

from .source_authority import SIGNED_SOURCES


PURPOSES = {
    "requirement": set(SIGNED_SOURCES),
    "fact": {*SIGNED_SOURCES, "minutes", "chat", "case"},
    "proposal": {"minutes", "chat", "case"},
}
LABELS = {"requirement": "现行依据", "fact": "事实记录", "proposal": "经验或提议"}
SENTENCES = re.compile(r"[^。！？\n]+[。！？]?[^\S\n]*")


def claims_for(output, candidates, question):
    """The displayed claim is the verified source sentence, including its qualifications."""
    purposes, claims = output.get("purposes"), output.get("claims")
    if not isinstance(purposes, list) or not purposes or not all(
        isinstance(purpose, str) and purpose in PURPOSES for purpose in purposes
    ) or not isinstance(claims, list) or not claims or len(claims) > 12:
        return None
    verified = []
    for claim in claims:
        if not isinstance(claim, dict):
            return None
        kind, ref, quote = (claim.get(field) for field in ("kind", "ref", "quote"))
        if not all(isinstance(value, str) for value in (kind, ref, quote)):
            return None
        row = candidates.get(ref)
        if kind not in purposes or row is None or row["source_type"] not in PURPOSES[kind]:
            return None
        if kind == "requirement" and any(
            not mentioned(value, question) for value in json.loads(row["conditions"] or "{}").values()
        ):
            return None
        quote = quote.strip()
        # A fragment such as “允许...” must not discard a preceding negation or exception.
        sentences = [match[0].strip() for match in SENTENCES.finditer(row["body"])]
        start = row["body"].find(quote)
        if (len(quote) < 2 or start < 0 or not any(quote.startswith(sentence) for sentence in sentences)
                or not any(quote.endswith(sentence) for sentence in sentences)):
            return None
        verified.append(dict(kind=kind, ref=ref, quote=quote, recorded_on=row["recorded_on"]))
    refs = {claim["ref"] for claim in verified}
    if refs != set(output["citations"]) or output.get("topic_ref") not in refs:
        return None
    return verified


def render_claims(claims, purposes):
    sections = defaultdict(list)
    for claim in claims:
        kind, ref, quote, date = (claim[key] for key in ("kind", "ref", "quote", "recorded_on"))
        source = ref if kind == "requirement" else f"{date} · {ref}"
        sections[kind].append(f"「{quote}」({source})")
    return "\n".join(
        f"{LABELS[kind]}\n" + ("\n".join(sections[kind]) if sections[kind] else "缺少足够依据。")
        for kind in dict.fromkeys(purposes)
    )


def reported_conflict(output, candidates):
    """Record only conflicts involving multiple scoped, effective signed references."""
    refs = output.get("conflict_refs")
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        return set()
    if len(set(refs)) < 2 or not all(
        ref in candidates and candidates[ref]["source_type"] in SIGNED_SOURCES for ref in refs
    ):
        return set()
    return set(refs)


def applicable_ref(rows, question):
    """Resolve only a dimension explicitly declared on every competing clause."""
    if len(rows) < 2:
        return None
    scopes = [json.loads(row["conditions"] or "{}") for row in rows]
    for dimension in scopes[0]:
        values = [scope.get(dimension) for scope in scopes]
        if all(values) and len(set(values)) == len(values):
            matches = [row["ref"] for row, value in zip(rows, values, strict=True) if mentioned(value, question)]
            if len(matches) == 1:
                return matches[0]
    return None


def mentioned(value, question):
    if value.isascii():
        return re.search(rf"(?<![\w]){re.escape(value)}(?![\w])", question, re.IGNORECASE) is not None
    return value in question


def validated_conditions(conditions, body):
    if not isinstance(conditions, dict) or any(
        not isinstance(key, str) or not key.strip() or not isinstance(value, str)
        or not value.strip() or value != value.strip() or value not in body
        for key, value in conditions.items()
    ):
        raise ValueError("适用条件须按维度填写，条件值必须出现在对应正文中")
    return json.dumps(conditions, ensure_ascii=False, sort_keys=True)
