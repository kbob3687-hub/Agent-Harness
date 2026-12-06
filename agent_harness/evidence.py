"""Validate and render evidence according to what each conclusion is used for."""

from collections import defaultdict
import json
import re

from .source_authority import SIGNED_SOURCES
from .rule_text import different_values


PURPOSES = {
    "requirement": set(SIGNED_SOURCES),
    "fact": {*SIGNED_SOURCES, "minutes", "chat", "case"},
    "proposal": {"minutes", "chat", "case"},
}
LABELS = {"requirement": "现行依据", "fact": "事实记录", "proposal": "经验或提议"}
SENTENCES = re.compile(r"[^。！？；\n]+[。！？；]?[^\S\n]*")
MODAL = re.compile(r"严禁|禁止|不得|不允许|不可以|必须|务必|允许|可以")
PROHIBITIONS = {"严禁", "禁止", "不得", "不允许", "不可以"}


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


def render_claims(claims, purposes, space_names=None):
    sections = defaultdict(list)
    for claim in claims:
        kind, ref, quote, date = (claim[key] for key in ("kind", "ref", "quote", "recorded_on"))
        source = ref if kind == "requirement" else f"{date} · {ref}"
        prefix = f"[{space_names[ref]}] " if space_names and ref in space_names else ""
        sections[kind].append(f"{prefix}「{quote}」({source})")
    return "\n".join(
        f"{LABELS[kind]}\n" + ("\n".join(sections[kind]) if sections[kind] else "缺少足够依据。")
        for kind in dict.fromkeys(purposes)
    )


def competing_requirements(claims, candidates, active, question):
    """Compare signed clauses in the same active scope, including those missed by retrieval."""
    conflicts, alternatives, seen_pairs = set(), [], set()
    for index, claim in enumerate(claims):
        if claim["kind"] != "requirement":
            continue
        selected = candidates[claim["ref"]]
        for other in active.values():
            if (other["ref"] == selected["ref"] or other["source_type"] not in SIGNED_SOURCES
                    or other["space"] != selected["space"] or other["family"] != selected["family"]):
                continue
            if applicable_ref([selected, other], question) == selected["ref"]:
                continue
            if different_values(selected, other) or opposite_modalities(
                claim["quote"], other["body"]
            ):
                conflicts.update((selected["ref"], other["ref"]))
            else:
                pair = tuple(sorted((selected["ref"], other["ref"])))
                if pair not in seen_pairs:
                    seen_pairs.add(pair)
                    alternatives.append(dict(claim=index, ref=other["ref"], body=other["body"],
                                             conditions=json.loads(other["conditions"])))
    return conflicts, alternatives


def opposite_modalities(quote, body):
    def rules(text):
        for sentence in SENTENCES.findall(text):
            normalized = re.sub(r"\s+", "", sentence).rstrip("。！？")
            operators = list(MODAL.finditer(normalized))
            if len(operators) == 1:
                operator = operators[0]
                predicate = normalized[:operator.start()], normalized[operator.end():]
                yield predicate, operator[0] in PROHIBITIONS

    other_rules = set(rules(body))
    return any((predicate, not prohibited) in other_rules for predicate, prohibited in rules(quote))


def verify_assessment(assessment, purposes, claims, alternatives):
    """Apply the independent review only if it covers the full proposed answer and every alternative."""
    if not isinstance(assessment, dict):
        return None, "claim_review_unavailable", None
    expected = assessment.get("purposes")
    supported = assessment.get("supported_claims")
    comparisons = assessment.get("comparisons")
    if (not isinstance(expected, list) or not expected
            or any(not isinstance(kind, str) or kind not in PURPOSES for kind in expected)
            or not isinstance(supported, list)
            or any(type(index) is not int or not 0 <= index < len(claims) for index in supported)
            or not isinstance(comparisons, list) or len(comparisons) != len(alternatives)
            or any(value not in ("compatible", "conflict", "uncertain") for value in comparisons)):
        return None, "invalid_claim_review", None
    if set(expected) != set(purposes):
        return None, "purpose_mismatch", None
    kept = sorted(set(supported))
    if not kept or {claims[i]["kind"] for i in kept} != {claim["kind"] for claim in claims}:
        return None, "irrelevant_or_unsupported_claim", None
    kept_set = set(kept)
    conflicts = set()
    for related, comparison in zip(alternatives, comparisons, strict=True):
        if related["claim"] in kept_set and comparison != "compatible":
            conflicts.update((claims[related["claim"]]["ref"], related["ref"]))
    return conflicts, None, kept


def reported_conflict(output, candidates):
    """Record only conflicts involving multiple scoped, effective signed references."""
    refs = output.get("conflict_refs")
    if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
        return set()
    if len(set(refs)) < 2 or not all(
        ref in candidates and candidates[ref]["source_type"] in SIGNED_SOURCES for ref in refs
    ):
        return set()
    if len({candidates[ref]["space"] for ref in refs}) != 1:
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
