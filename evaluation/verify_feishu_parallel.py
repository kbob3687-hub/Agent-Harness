"""Evaluate the same multi-project Feishu fixture across retrieval modes."""

import argparse
from contextlib import closing, nullcontext
from getpass import getpass
import json
import re
import shutil
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from pathlib import Path

from agent_harness.harness import Harness, PACK, encode, execute
from agent_harness.tool_agent import ToolCallingChatModel
from evaluation.compare_dev import model_evidence


FIXTURE = Path(__file__).parent / "fixtures" / "feishu_parallel.json"
AS_OF = "2026-11-28T20:00:00+08:00"
MODES = ("template", "bare", "scoped_bm25", "tool_agent")


def make_pack(pack, documents):
    shutil.copytree(PACK, pack, ignore=shutil.ignore_patterns("eval", "grading"))
    manifest_file = pack / "config/manifest.json"
    manifest = json.loads(manifest_file.read_text("utf-8"))
    for doc in documents:
        relative = f"corpus/R0/{doc['id']}.md"
        text = [f"# {doc['title']}"]
        for family, heading, body in doc["sections"]:
            text.append(f"## {doc['id']}#{family} {heading}\n\n{body}")
        (pack / relative).write_text("\n\n".join(text) + "\n", "utf-8")
        manifest["documents"].append(dict(
            id=doc["id"], path=relative, title=doc["title"],
            space=doc["space"], owner=manifest["spaces"][doc["space"]]["owner"],
            source_type=doc["source_type"], recorded_on="2026-11-26",
            visibility=doc.get("visibility", "space_member"),
            allowed_users=doc.get("allowed_users", []), release="R0",
        ))
        manifest["releases"]["R0"]["documents"].append(doc["id"])
    manifest_file.write_text(encode(manifest), "utf-8")


def read_feishu_fixture(documents, receipt):
    """Use snapshots just fetched from Feishu, requiring exact section parity."""
    for doc in documents:
        row = receipt[doc["id"]]
        if not row.get("content_verified") or doc["title"] != row["title"]:
            raise ValueError(f"{doc['id']} lacks a verified Feishu snapshot")
        snapshot = row["sections"]
        if doc["sections"] != snapshot:
            raise ValueError(f"{doc['id']} differs from the frozen evaluation material")
        doc["sections"] = snapshot


def evaluate(case, trace, allowed):
    result = trace["result"]
    answer = result["answer"]
    citations = set(result.get("citations", ()))
    required = set(case.get("refs", ()))
    statuses = case["status"] if isinstance(case["status"], list) else [case["status"]]
    expected_facts = case.get("facts", ())
    steps = [event for event in trace["events"] if event["step"] == "tool_step"]
    model_refs = {item["ref"] for item in model_evidence(trace)}
    checks = {
        "status": result["status"] in statuses,
        "facts": all(re.search(pattern, answer) for pattern in expected_facts),
        "amount": "amount" not in case or result.get("amount") == case["amount"],
        "required_evidence": required <= citations,
        "forbidden_clues": not any(re.search(pattern, answer) for pattern in case.get("forbid", ())),
        "evidence_scope": (citations | model_refs) <= allowed,
        "tool_budget": len(steps) <= 3,
        "provider_ok": not any(event["step"] == "model_error" for event in trace["events"]),
    }
    return {
        "case": case["id"], "category": case["type"], "mode": trace["request"]["mode"],
        "passed": all(checks.values()), "checks": checks, "result": result,
        "run_id": trace["run_id"], "tool_calls": len(steps),
        "model_calls": trace["model_calls"], "model_refs": sorted(model_refs),
        "elapsed_ms": trace["events"][-1]["elapsed_ms"],
    }


def run(output, modes, api_key=None, receipt=None, pressure=False):
    fixture = json.loads(FIXTURE.read_text("utf-8"))
    if pressure:
        extra = json.loads(FIXTURE.with_name("feishu_parallel_pressure.json").read_text("utf-8"))
        fixture["documents"].extend(extra["documents"])
        fixture["cases"] = extra["cases"]
    if receipt:
        read_feishu_fixture(fixture["documents"], json.loads(receipt.read_text("utf-8")))
    output.mkdir(parents=True, exist_ok=False)
    with (
        TemporaryDirectory(prefix="harness-parallel-") as scratch,
        closing(sqlite3.connect(":memory:")) as db,
        (closing(ToolCallingChatModel.connect(api_key)) if set(modes) - {"template"}
         else nullcontext()) as model,
        (output / "turns.jsonl").open("w", encoding="utf-8", buffering=1) as turns,
        (output / "traces.jsonl").open("w", encoding="utf-8", buffering=1) as traces,
    ):
        pack = Path(scratch) / "pack"
        make_pack(pack, fixture["documents"])
        harness = Harness(db, pack=pack, model=model)
        execute(db, harness, "ingest")
        release = harness._release("R0")
        records = []
        for case in fixture["cases"]:
            for mode in modes:
                trace = execute(
                    db, harness, "ask", actor=case["actor"], workspace=case["space"],
                    question=case["question"], as_of=case.get("as_of", AS_OF),
                    release="R0", mode=mode,
                )
                project, decision = harness._scope(case["actor"], case["space"], case["question"])
                scope, params = harness._readable(case["actor"], release["seq"], project)
                allowed = {row[0] for row in db.execute(
                    "SELECT c.ref FROM chunks c JOIN docs d ON d.id=c.doc" + scope, params
                )} if decision == "ok" else set()
                row = evaluate(case, trace, allowed)
                records.append(row)
                turns.write(encode(row) + "\n")
                traces.write(encode({"case": case["id"], **trace}) + "\n")
                print(mode, case["id"], "PASS" if row["passed"] else "FAIL", flush=True)
        summary = {}
        for mode in modes:
            rows = [row for row in records if row["mode"] == mode]
            summary[mode] = {
                "passed": sum(row["passed"] for row in rows), "total": len(rows),
                "provider_errors": sum(not row["checks"]["provider_ok"] for row in rows),
                "model_calls": sum(row["model_calls"] for row in rows),
                "tool_calls": sum(row["tool_calls"] for row in rows),
                "median_ms": median(row["elapsed_ms"] for row in rows),
            }
        report = {
            "input": "verified_feishu_snapshot" if receipt else "local_fixture",
            "model": model.config["model"] if model else None,
            "suite": "pressure" if pressure else "parallel",
            "summary": summary,
        }
        (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
        print(encode(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--modes", choices=MODES, nargs="+", default=["template"])
    parser.add_argument("--prompt-key", action="store_true")
    parser.add_argument("--feishu-receipt", type=Path)
    parser.add_argument("--pressure", action="store_true")
    args = parser.parse_args()
    key = getpass("DeepSeek API key (input hidden): ") if args.prompt_key else None
    run(args.output, args.modes, key, args.feishu_receipt, args.pressure)
