"""Scoped hybrid retrieval and evidence validation for open-ended questions."""

from collections import defaultdict
from datetime import datetime
import json
import re

from .followup import recognize
from .grounded_model import ClaimReviewUnavailable
from . import tool_agent
from .rule_text import different_values
from .raw_ingest import EXPLICIT_DATE, _date
from .evidence import (
    applicable_ref, claims_for, competing_requirements, mentioned, opposite_modalities,
    render_claims, reported_conflict, verify_assessment,
)
from .review import sources_for
from .source_authority import SIGNED_SOURCES as SIGNED, source_authority


DAY = r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"
CLOCK = r"(?:\s*(\d{1,2}):(\d{2}))?"
RANGE = re.compile(DAY + CLOCK + r"\s*(?:至|到)\s*" + DAY + CLOCK)
START = re.compile(DAY + CLOCK + r"\s*起")
REPLACES = re.compile(r"替代\s*([A-Z]\d+#[a-z]+)")
CLAUSE_HEADING = re.compile(r"^[A-Z]\d+#[a-z]+\s+[^。！？\n]+$")
AUDIENCE = re.compile(r"[\u4e00-\u9fff]{2}专阅")
EVIDENCE_CUE = re.compile(
    r"参[见照阅]|另[见查]|详见|转引|待(?:确认|补证|签发|核实)|尚(?:待|未确认)|"
    r"查(?:阅|看)?\s*[^，。；！？\n]{1,35}(?:表|手册|签发单|纪要|通知)|"
    r"以[^，。；！？\n]{1,35}(?:表|手册|签发单|纪要|通知|#[a-z]+)\s*为准"
)


def effective_instant(value, instant):
    if not isinstance(value, str):
        raise ValueError("请提供有效的生效日期或带时区的时间")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        value += "T00:00:00+08:00"
    return instant(value)


def _stated_start(body):
    for match in EXPLICIT_DATE.finditer(body):
        follows = re.match(r"\s*(?:起|开始执行|生效|启用|施行)", body[match.end():])
        labeled = re.search(r"生效(?:时间|日期)?\s*[:：]\s*$", body[:match.start()])
        if follows or labeled:
            parsed = _date(match[0])
            if parsed is None:
                raise ValueError(f"无法解析生效日期 {match[0]}")
            return parsed
    return None


def index_windows(db, tz, instant):
    """Backfill pre-existing databases and index new releases in their transaction."""
    rows = db.execute(
        """SELECT c.*,d.source_type,d.recorded_on FROM chunks c JOIN docs d ON c.doc=d.id
           LEFT JOIN rule_windows w ON w.ref=c.ref WHERE w.ref IS NULL"""
    ).fetchall()
    inserts = []
    for row in rows:
        recorded = instant(row["recorded_on"] + "T00:00:00+08:00")
        starts, ends, replaces = recorded, None, None
        if row["source_type"] in SIGNED:
            year = int(row["recorded_on"][:4])

            def boundary(groups, target_year=year):
                month, day, hour, minute = (int(item or 0) for item in groups)
                return instant(
                    datetime(target_year, month, day, hour, minute, tzinfo=tz).isoformat()
                )

            if window := RANGE.search(row["body"]):
                start_groups = tuple(int(item or 0) for item in window.groups()[:4])
                end_groups = tuple(int(item or 0) for item in window.groups()[4:])
                starts = max(recorded, boundary(start_groups, year))
                ends = boundary(end_groups, year)
                if ends <= starts and end_groups <= start_groups:
                    ends = boundary(end_groups, year + 1)
                if ends <= starts:
                    raise ValueError(f"{row['ref']} 生效区间无效")
            elif row["starts"]:
                starts = max(recorded, row["starts"])
            elif dated := _stated_start(row["body"]):
                starts = max(recorded, effective_instant(dated, instant))
            elif start := START.search(row["body"]):
                starts = max(recorded, boundary(start.groups()))
            if row["starts"]:
                starts = max(starts, row["starts"])
            parent = REPLACES.search(row["body"])
            replaces = row["replaces"] or (parent[1] if parent else None)
        inserts.append((row["ref"], starts, ends, replaces))
    if inserts:
        db.executemany("INSERT OR IGNORE INTO rule_windows VALUES(?,?,?,?)", inserts)


def _audience_denied(harness, actor, snap, project, at, question):
    """Use audience labels in the manifest only; protected bodies are never queried."""
    labels = set(AUDIENCE.findall(question))
    if not labels:
        return False
    for doc in harness.docs.values():
        if (
            doc["space"] in (project, "team")
            and doc["visibility"] == "allowlist"
            and labels.intersection(AUDIENCE.findall(doc["title"]))
            and doc["recorded_on"] <= at[:10]
            and doc["release"] in ("R0", snap["name"])
            and actor not in doc.get("allowed_users", [])
        ):
            return True
    return False


def _pool(harness, actor, snap, project, at, group_refs=None):
    scope, params = harness._readable(actor, snap["seq"], project)
    visible, visible_params = harness._readable(actor, snap["seq"], project, group_refs=group_refs)
    rows = harness.db.execute(
        """WITH started AS (
           SELECT c.*,d.visibility,d.space,d.source_type,d.recorded_on,d.digest,
                  w.starts AS valid_from,w.ends AS valid_until,w.replaces AS predecessor,
                  coalesce(a.conditions, '{}') AS conditions, v.value AS rule_value
           FROM chunks c JOIN docs d ON c.doc=d.id JOIN rule_windows w ON c.ref=w.ref
           LEFT JOIN clause_conditions a ON a.ref=c.ref LEFT JOIN clause_values v ON v.ref=c.ref"""
        + scope
        + """ AND d.source_type!='archived' AND w.starts<=? AND (w.ends IS NULL OR ?<w.ends)
           )
           SELECT e.* FROM started e JOIN chunks c ON c.ref=e.ref JOIN docs d ON d.id=c.doc"""
        + visible + """ AND NOT EXISTS (
             SELECT 1 FROM knowledge_retirements k WHERE k.ref=e.ref
               AND k.release_seq<=? AND k.effective_from<=?
           ) AND NOT EXISTS (
             SELECT 1 FROM started newer WHERE newer.predecessor=e.ref
               AND newer.space=e.space AND newer.family=e.family
           ) ORDER BY e.ref""",
        (*params, at, at, *visible_params, snap["seq"], at),
    ).fetchall()
    return rows, visible, visible_params


def _retrieve(harness, trace, embedder, query, rows, scope, params, use_vector, top_k=None):
    if not rows:
        trace.log("retrieve", method="scoped_empty", top_k=top_k or 12, candidates=[])
        return []
    by_ref = {row["ref"]: row for row in rows}
    bm25_limit = max(10, top_k * 2) if top_k is not None else 10
    keyword = harness._rank(query, scope, params, limit=bm25_limit, candidate_refs=by_ref)
    ranked = [[(row["ref"], row["score"]) for row in keyword]]
    method = "FTS5/BM25"
    if use_vector:
        if embedder is None:
            raise ValueError("混合检索需要本地 BGE 向量模型")
        scores = harness.vector_scores(embedder, query, rows)
        vec_limit = max(12, top_k * 2) if top_k is not None else 12
        ranked.append(
            sorted(
                zip(by_ref, scores, strict=True), key=lambda item: (-item[1], item[0])
            )[:vec_limit]
        )
        method += "+BGE/cosine+RRF"
    fused = defaultdict(float)
    for channel in ranked:
        for rank, (ref, _) in enumerate(channel, 1):
            fused[ref] += 1 / (60 + rank)
    limit = top_k if top_k is not None else 12
    references = sorted(fused, key=lambda ref: (-fused[ref], ref))[:limit]
    if top_k is None:
        candidate_families = {by_ref[ref]["family"] for ref in references}
        # Include active peers in a recalled family so the model sees contradictory evidence too.
        references.extend(
            ref
            for ref, row in by_ref.items()
            if ref not in references
            and row["family"] in candidate_families
            and row["source_type"] in SIGNED
        )
    trace.log(
        "retrieve",
        method=method,
        embedding=embedder.name if use_vector else None,
        top_k=top_k or 12,
        eligible_count=len(rows),
        bm25=ranked[0],
        vector=ranked[1] if use_vector else [],
        candidates=[
            dict(ref=ref, space=by_ref[ref]["space"], rrf=fused[ref])
            for ref in references
        ],
    )
    return [by_ref[ref] for ref in references]


def _lineage(harness, scope, params, row, at, allowed_refs=None):
    """Return readable predecessor metadata without exposing superseded text."""
    chain, seen = [], {row["ref"]}
    predecessor = row["predecessor"]
    while predecessor and predecessor not in seen and len(chain) < 6:
        if allowed_refs is not None and predecessor not in allowed_refs:
            break
        previous = harness.db.execute(
            "SELECT c.ref,w.starts AS valid_from,w.replaces AS predecessor FROM chunks c"
            " JOIN docs d ON c.doc=d.id JOIN rule_windows w ON w.ref=c.ref"
            + scope
            + " AND c.ref=? AND w.starts<=? AND d.space=? AND c.family=?",
            (*params, predecessor, at, row["space"], row["family"]),
        ).fetchone()
        if previous is None:
            break
        seen.add(predecessor)
        chain.append({"ref": previous["ref"], "valid_from": previous["valid_from"]})
        predecessor = previous["predecessor"]
    return chain


def _grounded(output, candidates, *, allow_quoted_amounts=False):
    if output.get("status") not in ("answer", "clarify", "need_evidence"):
        return False
    refs = output.get("citations", [])
    if any(ref not in candidates for ref in refs):
        return False
    if output.get("status") != "answer":
        return output.get("amount") is None and output.get("unit") is None
    quotes = output.get("quotes")
    if not isinstance(quotes, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("ref"), str)
        and item["ref"] in refs
        and isinstance(item.get("quote"), str)
        and len(item["quote"].strip()) >= 2
        and item["quote"].strip() in candidates[item["ref"]]["body"]
        for item in quotes
    ):
        return False
    if {item["ref"] for item in quotes} != set(refs):
        return False
    authoritative = [ref for ref in refs if candidates[ref]["source_type"] in SIGNED]
    topic = output.get("topic_ref")
    if topic not in authoritative or set(authoritative) != set(refs):
        return False
    amount, unit = output.get("amount"), output.get("unit")
    row = candidates[topic]
    if amount is None:
        currency = r"(?<![\d.])(\d+(?:\.\d+)?)\s*元"
        mentioned = set(re.findall(currency, output["answer"]))
        supported = {value for item in quotes for value in re.findall(currency, item["quote"])}
        return unit is None and (mentioned <= supported if allow_quoted_amounts else not mentioned)
    return (
        type(amount) is int
        and isinstance(unit, str)
        and bool(unit.strip())
        and (row["amount"] is None or row["amount"] == amount)
        and re.search(rf"(?<!\d){amount}\s*元", row["body"]) is not None
        and all(
            any(
                re.search(rf"(?<!\d){int(value)}\s*元", candidates[ref]["body"])
                for ref in refs
            )
            for value in re.findall(r"(\d+)\s*元", output["answer"])
        )
    )


def _conflict_rows(topic, rows, question):
    if topic["source_type"] not in SIGNED:
        return []
    peers = [row for row in rows if row["space"] == topic["space"]
             and row["family"] == topic["family"] and row["source_type"] in SIGNED
             and applicable_ref([topic, row], question) is None]
    conflicts = [row for row in peers if different_values(topic, row)
                 or opposite_modalities(topic["body"], row["body"])]
    return sorted([topic, *conflicts], key=lambda row: row["ref"]) if conflicts else []


def _conflict(harness, trace, answer, project, topic, rows, on_conflict=None):
    same = _conflict_rows(topic, rows, trace.data["request"]["question"])
    if not same:
        return None
    family = topic["family"]
    refs = [row["ref"] for row in same]
    ticket, owner, decision = harness._ticket(
        trace, project, family, "confirm", "同级条款冲突 " + " / ".join(refs)
    )
    harness.db.executemany(
        "INSERT OR IGNORE INTO ticket_evidence(ticket,ref) VALUES(?,?)",
        [(ticket, ref) for ref in refs],
    )
    _log_evidence(trace, same)
    trace.log(
        "conflict_ticket",
        ticket=ticket,
        owner=owner,
        decision=decision,
        evidence_ids=refs,
    )
    alternatives = "；".join(row["ref"] + " " + row["body"] for row in same)
    trace.data["continuation"].update(family=family, conflict_refs=refs)
    if on_conflict:
        on_conflict("rule_conflict")
    return answer(
        "conflict",
        f"发现同级有效条款冲突：{alternatives}。已交给{owner}确认。",
        refs,
        family=family,
        ticket=ticket,
        owner=owner,
    )


def _log_evidence(trace, rows):
    for row in rows:
        trace.log(
            "evidence", ref=row["ref"], quote=row["body"], source_sha256=row["digest"],
            source_type=row["source_type"], **source_authority(row["source_type"]),
        )


def _verified_limit(output, topic, units):
    """Allow a source-only answer when generated prose fails but the signed amount checks out."""
    family = topic["family"]
    quotes = output.get("quotes")
    return (
        output["status"] == "answer"
        and topic["source_type"] == "sop"
        and topic["amount"] is not None
        and family in units
        and type(output.get("amount")) is int
        and output["amount"] == topic["amount"]
        and output.get("unit") == units[family]
        and topic["ref"] in output["citations"]
        and isinstance(quotes, list)
        and any(
            isinstance(item, dict)
            and item.get("ref") == topic["ref"]
            and isinstance(item.get("quote"), str)
            and item["quote"].strip() in topic["body"]
            and re.search(rf"(?<!\d){topic['amount']}\s*元", item["quote"])
            for item in quotes
        )
    )


def _matches_unit(output, topic, units):
    if output.get("amount") is None:
        return True
    if topic["family"] in units:
        return output.get("unit") == units[topic["family"]]
    unit = output.get("unit")
    if not isinstance(unit, str) or not unit.strip():
        return False
    per_unit = "".join("每" + part for part in unit.split("/"))
    return unit in topic["body"] or per_unit in topic["body"]


def _render_signed(output, candidates, units):
    lines = [candidates[ref]["body"] for ref in dict.fromkeys(output["citations"])]
    topic = candidates[output["topic_ref"]]
    if topic["amount"] is not None and units.get(topic["family"]) and output.get("amount") == topic["amount"]:
        lines.insert(0, f"上限为 {topic['amount']} 元/{units[topic['family']]}。")
    return "\n".join(lines)


def ask(
    harness, trace, snap, actor, workspace, question, at, mode, continue_from, units, group_refs=None, top_k=None
):
    original_at = at
    structured = getattr(harness.model, "structured_claims", False) is True
    prior = harness._prior_intent(actor, continue_from, mode) if continue_from else None
    names = [
        space["name"] for key, space in harness.m["spaces"].items() if key != "team"
    ]
    followup = None
    if prior:
        # Only a previous user query is reused, never previous retrieved text or answers.
        terms = tuple(set(re.findall(r"[\u4e00-\u9fff]{2,}", prior.get("query", ""))))
        followup = recognize(question, names, prior.get("family"), at, terms,
                             subsidy_demo=harness.subsidy_demo and not structured)
    previous_project = (
        prior["project"]
        if prior and (followup or prior.get("conflict_refs")) and workspace in (None, prior["workspace"])
        else None
    )
    projects, scope_status = harness._scope_projects(actor, workspace, question, previous_project)
    if (
        scope_status == "clarify"
        and prior
        and len(prior.get("projects") or ()) > 1
        and (followup or prior.get("conflict_refs"))
        and workspace in (None, prior["workspace"])
    ):
        member = harness.m["actors"].get(actor, {}).get("member", [])
        if all(p in member for p in prior["projects"]):
            projects, scope_status = list(prior["projects"]), "compare"
    project = projects[0] if len(projects) == 1 else None
    comparison_mode = scope_status == "compare" and len(projects) > 1
    trace.log("scope", decision=scope_status, project=project, projects=projects)
    validating_first_pass = None

    def answer(status, message, refs=(), renderer="local_template", **fields):
        if validating_first_pass is not None:
            reason = "provider_error" if fields.get("model_status") == "provider_error" else f"validated_{status}"
            trace.log("auto_route", path="fast", reason=reason, topic_ref=validating_first_pass.get("topic_ref"))
        if status == "answer":
            message = harness._with_outdated_notice(
                trace, message, project, at, refs, fields
            )
        sources = sources_for(harness.db, refs)
        if sources:
            fields["sources"] = sources
            for source in sources:
                trace.log("raw_source", **source)
        trace.log("render", renderer=renderer, evidence_ids=list(refs))
        extra = {"spaces": projects} if projects else {}
        return trace.finish(
            harness.db,
            status=status,
            answer=message,
            citations=list(refs),
            space=project,
            as_of=at,
            release=snap["name"],
            **extra,
            **fields,
        )

    if scope_status == "deny":
        trace.log("retrieval_skipped", reason="scope_denied")
        return answer("deny", "当前无访问权限。")
    if scope_status == "clarify":
        trace.data["continuation"] = {"family": None, "query": question}
        return answer("clarify", "请指定本次查询的一个项目。")
    query = question
    if followup:
        trace.log(
            "resume_intent",
            source_run_id=continue_from,
            previous_project=prior["project"] or prior.get("projects"),
            project=project,
        )
        if followup.date_error:
            return answer("clarify", "请指定一个有效的查询日期和时刻。")
        reason = "caller_as_of"
        if followup.requested_date:
            at, reason = followup.requested_date, "explicit_date"
        elif followup.after_effective:
            if not project:
                trace.log("resolve_as_of", reason="ambiguous_or_missing_effective_at")
                return answer("clarify", "当前快照缺少唯一的新规生效时点，请指定日期。")
            scope, params = harness._readable(actor, snap["seq"], project, group_refs=group_refs)
            dates = harness.db.execute(
                "SELECT DISTINCT w.starts FROM chunks c JOIN docs d ON c.doc=d.id "
                "JOIN rule_windows w ON c.ref=w.ref"
                + scope
                + " AND c.family=? AND d.space=? AND d.source_type='sop' AND w.starts>?",
                (*params, prior["family"], project, prior["as_of"]),
            ).fetchall()
            if len(dates) != 1:
                trace.log("resolve_as_of", reason="ambiguous_or_missing_effective_at")
                return answer("clarify", "当前快照缺少唯一的新规生效时点，请指定日期。")
            at, reason = dates[0]["starts"], "signed_effective_at"
            if original_at != prior["asked_as_of"] and original_at >= at:
                at, reason = original_at, "caller_after_effective_at"
        elif followup.same_time or original_at == prior["asked_as_of"]:
            at, reason = prior["as_of"], "previous_as_of"
        trace.log(
            "resolve_as_of", reason=reason, as_of=at, previous_as_of=prior["as_of"]
        )
        trace.data["request"].update(asked_as_of=original_at, as_of=at)
        query = " ".join((question, prior.get("query", "")))
    if group_refs is None and any(_audience_denied(harness, actor, snap, proj, at, question) for proj in projects):
        trace.log("retrieval_skipped", reason="document_scope_denied")
        return answer("deny", "当前无权限读取所请求的专阅资料。")

    if not comparison_mode:
        rows, scope, params = _pool(harness, actor, snap, project, at, group_refs)
        per_project_pools = [(project, rows, scope, params)]
    else:
        rows_by_ref = {}
        with harness._read_snapshot():
            per_project_pools = [(proj, *_pool(harness, actor, snap, proj, at, group_refs)) for proj in projects]
        for _, p_rows, _, _ in per_project_pools:
            for r in p_rows:
                rows_by_ref.setdefault(r["ref"], r)
        rows = list(rows_by_ref.values())
        allowed_spaces = [*projects, "team"]
        placeholders = ",".join("?" for _ in allowed_spaces)
        scope, params = harness._readable(actor, snap["seq"], None, group_refs=group_refs)
        scope += f" AND d.space IN ({placeholders})"
        params += (*allowed_spaces,)

    initial_rows = supplemental_rows = rows
    if group_refs is not None:
        rows = [r for r in rows if r["source_type"] != "archived"
                and not CLAUSE_HEADING.fullmatch(r["body"].strip())]
        initial_rows = [r for r in rows if r["space"] in projects and
                        (r["source_type"] in SIGNED or structured and r["source_type"] in ("minutes", "chat", "case"))]
        supplemental_rows = [r for r in rows if r["space"] == "team" or
                             r["source_type"] in ("minutes", "chat", "case", "feishu_baseline")]
    active = {row["ref"]: row for row in rows}
    if mode == "template":
        from .offline import extract_answer

        trace.data["continuation"] = {"query": query, "family": None}
        return extract_answer(harness, trace, answer, per_project_pools, query, at, group_refs)
    same_scope = prior and (prior["project"] == project if not comparison_mode else prior.get("projects") == projects)
    pending_refs = set(prior.get("conflict_refs", ())) if same_scope else set()
    if pending_refs and not followup:
        query = f'{question} {prior["query"]}'
    if pending_refs - active.keys():
        replacements = {entry["ref"] for row in rows if row["source_type"] in SIGNED
                        for entry in _lineage(harness, scope, params, row, at, group_refs)}
        if pending_refs - active.keys() <= replacements:
            trace.log("conflict_resolution", reason="effective_replacement", refs=sorted(pending_refs))
            pending_refs.clear()

    use_vector = mode in ("hybrid", "auto") and (group_refs is None or harness.embedder is not None)
    if not comparison_mode:
        found = _retrieve(
            harness,
            trace,
            harness.embedder,
            query,
            initial_rows,
            scope,
            params,
            use_vector,
            top_k,
        )
    else:
        per_k = max(1, (top_k + len(projects) - 1) // len(projects)) if top_k is not None else 6
        initial_ref_set = {r["ref"] for r in initial_rows}
        per_found = []
        for _proj, p_rows, p_scope, p_params in per_project_pools:
            p_initial = [r for r in p_rows if r["ref"] in initial_ref_set] if group_refs is not None else p_rows
            per_found.append(
                _retrieve(harness, trace, harness.embedder, query, p_initial, p_scope, p_params, use_vector, per_k)
            )
        found = []
        seen_found = set()
        max_len = max((len(hits) for hits in per_found), default=0)
        for idx in range(max_len):
            for hits in per_found:
                if idx < len(hits):
                    row = hits[idx]
                    if row["ref"] not in seen_found:
                        seen_found.add(row["ref"])
                        found.append(row)
                        if top_k is not None and len(found) >= top_k:
                            break
            if top_k is not None and len(found) >= top_k:
                break

    trace.data["continuation"] = {
        "family": prior.get("family") if followup or pending_refs else None,
        "query": prior.get("query", question) if followup or pending_refs else question,
    }
    if pending_refs:
        trace.data["continuation"]["conflict_refs"] = sorted(pending_refs)
        found.extend(active[ref] for ref in sorted(pending_refs & active.keys())
                     if ref not in {row["ref"] for row in found})
    if not found and mode not in ("auto", "tool_agent") and not pending_refs:
        return answer("need_evidence", "当前项目在该时点缺少可用依据。")
    if (
        not comparison_mode and not structured and group_refs is None
        and harness.subsidy_demo and mode != "auto"
        and "电子回执" in question
        and (mode == "tool_agent" or any(row["family"] == "receipt" for row in found))
    ):
        return harness._answer_receipt(
            trace, answer, actor, project, snap["seq"], at, question, rows=rows
        )

    evidence = [
        {
            **harness._evidence(row),
            "valid_from": row["valid_from"],
            "valid_until": row["valid_until"],
            "conditions": row["conditions"],
        }
        for row in found
    ]
    candidates = {row["ref"]: row for row in found}
    context = {
        "question": question,
        "as_of": at,
    }
    if comparison_mode:
        context["resolved_projects"] = [harness.m["spaces"][p]["name"] for p in projects]
        context["comparison_mode"] = True
    else:
        context["resolved_project"] = harness.m["spaces"][project]["name"]
    if group_refs is not None:
        context["group_qa"] = True
    if followup or pending_refs:
        context["prior_question"] = prior.get("query", "")
    if pending_refs:
        context["unresolved_conflict_refs"] = sorted(pending_refs & active.keys())

    def confirm_conflict():
        refs = sorted(pending_refs & active.keys())
        if len(refs) < 2 or len(refs) != len(pending_refs):
            return answer("need_evidence", "仍缺少解决前次分歧的有效依据。")
        family = trace.data["continuation"]["family"] or active[refs[0]]["family"]
        trace.data["continuation"].update(family=family, conflict_refs=refs)
        ticket_space = project or (
            active[refs[0]]["space"] if active[refs[0]]["space"] != "team" else projects[0]
        )
        ticket, owner, decision = harness._ticket(trace, ticket_space, family, "confirm", "有效条款冲突 " + " / ".join(refs))
        harness.db.executemany("INSERT OR IGNORE INTO ticket_evidence(ticket,ref) VALUES(?,?)",
                               [(ticket, ref) for ref in refs])
        _log_evidence(trace, [active[ref] for ref in refs])
        trace.log("conflict_ticket", ticket=ticket, owner=owner, decision=decision, evidence_ids=refs)
        return answer("conflict", f"适用依据存在分歧，已交给{owner}确认。工单 #{ticket}。",
                      refs, family=family, ticket=ticket, owner=owner)

    def validate(output, candidates, proposed=None, tools_used=None):
        def stop(reason):
            if tools_used is not None:
                trace.log(
                    "agent_stop",
                    reason=reason,
                    tool_calls=tools_used,
                    read_refs=sorted(candidates),
                )

        if output:
            ref = output.get("topic_ref")
            topic = candidates.get(ref) if isinstance(ref, str) else None
            if output["status"] == "answer" and comparison_mode and not set(projects).issubset(
                {candidates[r]["space"] for r in output["citations"] if r in candidates}
            ):
                return None
            pending_refs.update(reported_conflict(output, candidates))
            applicable = None
            if pending_refs:
                applicable = applicable_ref([active[r] for r in sorted(pending_refs)], question) \
                    if pending_refs <= active.keys() else None
                if not applicable or ref != applicable or output["status"] != "answer":
                    stop("rule_conflict")
                    return confirm_conflict()
            if (structured or "claims" in output) and output["status"] == "answer":
                claims = claims_for(output, candidates, query)
                if claims is None:
                    return None
                if applicable:
                    decisive = {claim["ref"] for claim in claims if claim["kind"] == "requirement"}
                    if decisive & pending_refs != {applicable}:
                        return None
                conflicts, alternatives = competing_requirements(claims, candidates, active, question)
                if conflicts:
                    pending_refs.update(conflicts)
                    trace.log("model_validation", decision="rejected", reason="detected_rule_conflict",
                              evidence_ids=sorted(conflicts))
                    stop("rule_conflict")
                    return confirm_conflict()
                if len(alternatives) > 24:
                    trace.log("model_validation", decision="rejected", reason="too_many_competing_requirements")
                    return None
                review = getattr(harness.model, "review_claims", None)
                review_claims = [
                    {
                        **claim,
                        "source_type": candidates[claim["ref"]]["source_type"],
                        "conditions": json.loads(candidates[claim["ref"]]["conditions"]),
                    }
                    for claim in claims
                ]
                try:
                    assessment = review(trace, context, review_claims, alternatives) if review else None
                except ClaimReviewUnavailable:
                    trace.log("model_validation", decision="rejected", reason="provider_error", task="claim_review")
                    stop("provider_error")
                    return tool_fallback(model_status="provider_error")
                conflicts, reason, kept = verify_assessment(assessment, output["purposes"], claims, alternatives)
                if reason:
                    trace.log("model_validation", decision="rejected", reason=reason)
                    return None
                if conflicts:
                    pending_refs.update(conflicts)
                    trace.log("model_validation", decision="rejected", reason="reviewed_rule_conflict",
                              evidence_ids=sorted(conflicts))
                    stop("rule_conflict")
                    return confirm_conflict()
                claims = [claims[i] for i in kept]
                if comparison_mode and not set(projects).issubset(
                    {candidates[c["ref"]]["space"] for c in claims}
                ):
                    trace.log("model_validation", decision="rejected", reason="comparison_missing_project")
                    return None
                if applicable:
                    decisive = {c["ref"] for c in claims if c["kind"] == "requirement"}
                    if decisive & pending_refs != {applicable}:
                        trace.log("model_validation", decision="rejected", reason="unresolved_conflict_claim")
                        return None
                    trace.log("conflict_resolution", reason="applicability", ref=applicable)
                    pending_refs.clear()
                    trace.data["continuation"].pop("conflict_refs", None)
                refs = list(dict.fromkeys(c["ref"] for c in claims))
                if topic is None or topic["ref"] not in refs:
                    topic = candidates[refs[0]]
                trace.data["continuation"]["family"] = topic["family"]
                _log_evidence(trace, [candidates[r] for r in refs])
                trace.log("model_validation", decision="accepted", quote_checked=True, purposes=output["purposes"])
                stop("validated_answer")
                fields = {"family": topic["family"], "claims": claims,
                          "purposes": output["purposes"], "model_status": "accepted",
                          "decisive_citations": list(dict.fromkeys(c["ref"] for c in claims if c["kind"] == "requirement"))}
                amount, unit = output.get("amount"), output.get("unit")
                if type(amount) is int and isinstance(unit, str) and unit and any(
                    c["kind"] == "requirement" and re.search(rf"(?<![\d.]){amount}\s*元", c["quote"])
                    and unit in c["quote"] for c in claims
                ):
                    fields.update(amount=amount, unit=unit)
                space_names = None
                if comparison_mode or len({candidates[c["ref"]]["space"] for c in claims}) > 1:
                    space_names = {
                        c["ref"]: harness.m["spaces"].get(
                            candidates[c["ref"]]["space"], {}
                        ).get("name", candidates[c["ref"]]["space"])
                        for c in claims
                    }
                return answer("answer", render_claims(claims, output["purposes"], space_names=space_names), refs,
                              renderer="verified_source_claims", **fields)
            if not structured and group_refs is not None and output["status"] == "answer":
                if not topic or not all(tool_agent.relevant_clause(question, candidates[r]["body"])
                                        for r in {ref, *output["citations"]} if r in candidates):
                    trace.log("model_validation", decision="rejected", reason="irrelevant_clause")
                    return None
            if topic:
                trace.log(
                    "intent",
                    selected_ref=ref,
                    family=topic["family"],
                    method="model_evidence_selection",
                )
                trace.data["continuation"]["family"] = topic["family"]
                if not structured:
                    for cited in dict.fromkeys([ref, *output["citations"]]):
                        row = candidates.get(cited)
                        if row is not None:
                            owner_space = project or (row["space"] if row["space"] in projects else projects[0])
                            conflict = _conflict(harness, trace, answer, owner_space, row, rows, on_conflict=stop)
                            if conflict:
                                return conflict
            if (
                (topic or ((structured or group_refs is not None) and output["status"] != "answer" and ref is None))
                and (topic is None or _matches_unit(output, topic, units))
                and _grounded(output, candidates, allow_quoted_amounts=group_refs is not None)
            ):
                status, refs = output["status"], output["citations"]
                fields = {"family": topic["family"] if topic else None, "model_status": "accepted"}
                if status == "answer":
                    if any(not mentioned(v, query) for r in refs
                           for v in json.loads(candidates[r]["conditions"]).values()):
                        return None
                    fields.update(
                        amount=output.get("amount"),
                        unit=output.get("unit"),
                        decisive_citations=list(refs),
                    )
                if status == "need_evidence" and topic and proposed == ref:
                    ticket_space = project or (
                        topic["space"] if topic["space"] != "team" else projects[0]
                    )
                    ticket, owner, decision = harness._ticket(
                        trace,
                        ticket_space,
                        topic["family"],
                        "supplement",
                        f"补充 {ref} 对应的正式依据",
                    )
                    harness.db.execute(
                        "INSERT OR IGNORE INTO ticket_evidence(ticket,ref) VALUES(?,?)",
                        (ticket, ref),
                    )
                    fields.update(ticket=ticket, owner=owner)
                    trace.log(
                        "supplement_ticket",
                        ticket=ticket,
                        owner=owner,
                        decision=decision,
                        evidence_ids=[ref],
                    )
                _log_evidence(trace, [candidates[r] for r in refs])
                trace.log(
                    "model_validation",
                    decision="accepted",
                    scope_checked=True,
                    quote_checked=status == "answer",
                )
                stop(f"validated_{status}")
                return answer(
                    status,
                    (_render_signed(output, candidates, units)
                     if status == "answer" else "当前证据不足，暂时无法确认。" if status == "need_evidence"
                     else output["answer"]),
                    refs,
                    renderer="validated_grounded_model",
                    **fields,
                )
            problem = "scope_or_quote_validation_failed"
            if (not structured and group_refs is None and topic and not comparison_mode
                    and all(mentioned(v, query) for v in json.loads(topic["conditions"]).values())
                    and _verified_limit(output, topic, units)):
                trace.log(
                    "model_validation", decision="source_only_fallback", reason=problem
                )
                _log_evidence(trace, [topic])
                stop("verified_signed_source")
                return answer(
                    "answer",
                    topic["body"],
                    [topic["ref"]],
                    family=topic["family"],
                    amount=topic["amount"],
                    unit=units[topic["family"]],
                    renderer="verified_signed_source",
                    model_status="source_only_fallback",
                )
        return None

    pending_conflict = None
    receipt_exception = False
    first_evidence = []

    def finish_tools(output, read, proposed, tools_used):
        if pending_conflict:
            if tools_used is not None:
                trace.log(
                    "agent_stop",
                    reason="rule_conflict",
                    tool_calls=tools_used,
                    read_refs=sorted(read),
                )
            trace.data["continuation"]["family"] = pending_conflict["family"]
            conflict_project = project or (pending_conflict["space"] if pending_conflict["space"] in projects else projects[0])
            return _conflict(
                harness, trace, answer, conflict_project, pending_conflict, rows
            )
        if receipt_exception:
            if tools_used is not None:
                trace.log(
                    "agent_stop",
                    reason="receipt_exception",
                    tool_calls=tools_used,
                    read_refs=sorted(read),
                )
            return harness._answer_receipt(
                trace, answer, actor, project, snap["seq"], at, question, rows=rows
            )
        return validate(output, read, proposed, tools_used)

    def tool_fallback(**fields):
        if pending_refs:
            return confirm_conflict()
        if pending_conflict or receipt_exception:
            return finish_tools({}, {}, None, None)
        return answer("need_evidence", "暂时无法从当前证据验证答案。", **fields)

    if mode == "auto":
        # The workbench keeps its dedicated receipt escalation and owner workflow.
        from .subsidy_demo import RECEIPT_EXCEPTION

        receipt_exception = harness.subsidy_demo and not structured and group_refs is None and "电子回执" in question and bool(
            RECEIPT_EXCEPTION.search(question)
        )
        fast_rows = candidates
        if not structured and group_refs is not None:
            fast_rows = {
                ref: row for ref, row in candidates.items()
                if tool_agent.relevant_clause(question, row["body"])
            }
        first = None
        ref = None
        problem = "irrelevant_initial_evidence" if candidates else "no_candidates"
        missing_compare_project = comparison_mode and not set(projects).issubset(
            {row["space"] for row in found}
        )
        if not missing_compare_project and fast_rows:
            first_evidence = [item for item in evidence if item["ref"] in fast_rows]
            first, problem = harness.model.generate(trace, context, first_evidence)
            if problem == "provider_error":
                trace.log("auto_route", path="fast", reason=problem, topic_ref=None)
                return tool_fallback(model_status=problem)
            ref = first.get("topic_ref") if first else None
        topic = fast_rows.get(ref) if isinstance(ref, str) else None
        if first:
            pending_refs.update(reported_conflict(first, fast_rows))
        if missing_compare_project:
            reason = "comparison_missing_project"
        elif (
            not structured and topic
            and _conflict_rows(topic, rows, question)
        ):
            pending_conflict = topic
            reason = "rule_conflict"
        elif pending_refs:
            reason = "rule_conflict"
            trace.data["continuation"]["conflict_refs"] = sorted(pending_refs)
            context["unresolved_conflict_refs"] = sorted(pending_refs & active.keys())
        elif receipt_exception or tool_agent.FEEDBACK_REQUEST.search(question):
            reason = "feedback_needed"
        elif not first:
            reason = problem or "invalid_first_pass"
        elif first["status"] == "need_evidence":
            reason = "evidence_gap"
        elif comparison_mode and first["status"] == "answer" and not set(projects).issubset(
            {fast_rows[key]["space"] for key in first.get("citations", []) if key in fast_rows}
        ):
            reason = "comparison_missing_project"
        elif not structured and topic and any(
            EVIDENCE_CUE.search(row["body"])
            for key in {ref, *first["citations"]}
            if (row := fast_rows.get(key))
        ):
            reason = "evidence_reference_or_pending"
        else:
            valid_topic = topic is not None or (
                group_refs is not None and first["status"] == "clarify" and ref is None
            )
            if (
                structured or "claims" in first or (valid_topic
                and (topic is None or _matches_unit(first, topic, units))
                and _grounded(first, fast_rows, allow_quoted_amounts=group_refs is not None))
            ):
                validating_first_pass = first
                verdict = validate(first, fast_rows)
                if verdict is not None:
                    return verdict
                validating_first_pass = None
            reason = "unverified_first_pass"
        trace.log("auto_route", path="tool_agent", reason=reason, topic_ref=ref)

    if mode in ("tool_agent", "auto"):
        result = tool_agent.run(
            harness,
            trace,
            context,
            found,
            rows,
            lambda value, primary: _retrieve(
                harness, trace, harness.embedder, value, initial_rows if primary else supplemental_rows,
                scope, params, harness.embedder is not None, top_k
            ),
            lambda row: _lineage(harness, scope, params, row, at, group_refs),
            finish_tools,
            first_evidence=first_evidence,
            group_search=group_refs is not None,
            top_k=top_k,
        )
        return result if result is not None else tool_fallback()

    correction = None
    for _ in range(2):
        output, problem = harness.model.generate(trace, context, evidence, correction)
        if output:
            result = validate(output, candidates)
            if result is not None:
                return result
            problem = "scope_or_quote_validation_failed"
        trace.log("model_validation", decision="rejected", reason=problem)
        if problem == "provider_error":
            break
        correction = "按系统的 JSON 格式返回 topic_ref、有效引用和逐字引文。缺关键适用条件请先提问。"
        if structured:
            correction += "只保留直接回答所问对象的 claims；citations 必须与这些 claims 的 ref 完全一致。"
    if pending_refs:
        return confirm_conflict()
    return answer("need_evidence", "暂时无法从当前证据验证答案。", model_status=problem)
