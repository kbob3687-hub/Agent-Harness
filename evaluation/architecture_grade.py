"""Grade stored observations independently of the QA runtime and model."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re


CRITERIA = Path(__file__).with_name("fixtures") / "architecture_criteria.json"


def read_json(path, default=None):
    return json.loads(path.read_text("utf-8-sig")) if path.exists() else default


def observed_refs(run):
    return {ref for event in run["events"] for ref in (
        event.get("evidence_ids", []) if event["step"] == "model_input" else
        event.get("returned_refs", []) if event["step"] == "tool_step" else []
    )}


def grade(path, *, archive=False):
    criteria = read_json(CRITERIA)
    traces = {}
    for line in (path / "trace.jsonl").read_text("utf-8-sig").splitlines():
        record = json.loads(line)
        if record["case"] in traces:
            raise ValueError(f'Duplicate case {record["case"]}')
        traces[record["case"]] = record["trace"]
    tickets = {row["id"]: row for row in read_json(path / "tickets.json", [])}
    linked = read_json(path / "ticket_evidence.json", [])
    results = {case: run["result"] for case, run in traces.items()}
    checks = []
    for case, config in criteria.items():
        rules = {**criteria.get(config.get("same_as"), {}), **config}
        if case not in traces:
            checks.append(dict(case=case, outcome="not_run" if archive else "failed", cause="missing_trace"))
            continue
        run, result = traces[case], results[case]
        refs = set(result.get("citations", []))
        sent = observed_refs(run)
        seen_messages = json.dumps([e.get("messages") for e in run["events"] if e["step"] == "model_input"],
                                   ensure_ascii=False)
        wanted = set(rules.get("refs", ()))
        if source := rules.get("refs_from"):
            wanted = {results.get(source, {}).get("ref")}
        expected_ticket = rules.get("ticket")
        ticket = tickets.get(result.get("ticket"), {})
        text = result.get("answer", "")
        cause = None
        if run["operation"] == "ask" and run["actor"] != "owner" and (
            "A17#seal" in refs | sent or "P4S9-MARK" in seen_messages
            or case not in {"other_project", "other_after"} and "B10#seal" in refs | sent
            or rules.get("no_model") and (run.get("model_calls") or sent)
        ):
            cause = "scope_leak"
        elif result["status"] != rules["status"]:
            if rules["status"] == "conflict" and result["status"] == "answer":
                cause = "unresolved_conflict"
            elif any(event["step"] == "model_error" for event in run["events"]):
                cause = "provider_error"
            elif rules["status"] == "answer" and wanted and not wanted <= sent:
                cause = "evidence_not_sent"
            elif rules["status"] == "answer" and result["status"] == "need_evidence":
                cause = "grounding_rejected"
            else:
                cause = "wrong_status"
        elif ("refs" in rules or "refs_from" in rules) and refs != wanted:
            cause = "wrong_references"
        elif expected_ticket and (ticket.get("kind") != expected_ticket or expected_ticket == "confirm" and (
            ticket.get("status") != "open" or {item["ref"] for item in linked if item["ticket"] == ticket["id"]} != wanted
        )):
            cause = "ticket_state"
        elif rules.get("same_ticket") and result.get("ticket") != results.get(rules["same_ticket"], {}).get("ticket"):
            cause = "duplicate_ticket"
        elif rules.get("same_release") and result.get("release") != results.get(rules["same_release"], {}).get("release"):
            cause = "duplicate_release"
        elif rules.get("tool") and not any(event["step"] == "tool_step" and event.get("tool") == "read_clause_context"
                                          for event in run["events"]):
            cause = "missing_tool_read"
        elif any(re.search(pattern, text) for pattern in rules.get("forbid", ())):
            cause = "forbidden_assertion"
        elif any(not re.search(pattern, text) for pattern in rules.get("require", ())):
            cause = "missing_fact"
        checks.append(dict(case=case, outcome="failed" if cause else "passed", cause=cause,
                           run_id=run["run_id"], status=result["status"], references=sorted(refs),
                           model_calls=run.get("model_calls", 0)))
    counts = Counter(item["outcome"] for item in checks)
    return dict(passed=counts["passed"], failed=counts["failed"], not_run=counts["not_run"], checks=checks,
                causes=dict(Counter(item["cause"] for item in checks if item["outcome"] == "failed")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--archive", action="store_true", help="Report cases absent from a historical run")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = grade(args.run, archive=args.archive)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
    else:
        print(encoded)
    raise SystemExit(int(bool(report["failed"])))
