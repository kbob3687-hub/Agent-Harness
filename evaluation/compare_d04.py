"""Run the three model-backed paths for the D04 development case."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from agent_harness.harness import PACK, ROOT, Harness, encode, execute
from agent_harness.model_client import ChatModel


def compare(model, output):
    cases = (PACK / "eval/dev/inputs.jsonl").read_text("utf-8").splitlines()
    case = next(case for case in map(json.loads, cases) if case["id"] == "D04")
    params = {key: case[key] for key in ("actor", "workspace", "as_of", "release")}
    params["question"] = case["turns"][0]["user"]
    output.mkdir(parents=True, exist_ok=False)
    with (
        TemporaryDirectory() as tmp,
        closing(sqlite3.connect(Path(tmp) / "verify.db")) as db,
    ):
        harness = Harness(db, model=model)
        execute(db, harness, "ingest")
        traces = [
            execute(db, harness, "ask", **params, mode=mode)
            for mode in ("bare", "rag", "harness")
        ]
    (output / "trace.jsonl").write_text(
        "".join(encode(trace) + "\n" for trace in traces), "utf-8"
    )
    results = {}
    for trace in traces:
        calls = [event for event in trace["events"] if event["step"] == "model_input"]
        returned = [
            event for event in trace["events"] if event["step"] == "model_output"
        ]
        errors = [event for event in trace["events"] if event["step"] == "model_error"]
        results[trace["request"]["mode"]] = {
            "run_id": trace["run_id"],
            **trace["result"],
            "evidence_ids_by_call": [event["evidence_ids"] for event in calls],
            "calls": trace["model_calls"],
            "responses": [
                {
                    key: event[key]
                    for key in ("response_id", "model", "duration_ms", "usage")
                }
                for event in returned
            ],
            "errors": [
                {key: event[key] for key in ("error", "http_status")}
                for event in errors
            ],
        }
    bare, rag, governed = (results[mode] for mode in ("bare", "rag", "harness"))
    checks = {
        "bare_received_no_evidence": bare["evidence_ids_by_call"] == [[]],
        "rag_received_readable_evidence": bool(
            rag["evidence_ids_by_call"] and rag["evidence_ids_by_call"][0]
        )
        and "Q07#audit" not in rag["evidence_ids_by_call"][0],
        "baselines_returned": bare["model_status"] == rag["model_status"] == "ok",
        "harness_received_only_current_clause": bool(governed["evidence_ids_by_call"])
        and all(ids == ["Q02#meal"] for ids in governed["evidence_ids_by_call"]),
        "harness_validated_model_result": governed.get("model_status") == "accepted"
        and (governed["amount"], governed["unit"], governed["citations"])
        == (40, "人/日", ["Q02#meal"]),
    }
    report = {
        "case": case["id"],
        "question": params["question"],
        "checks": checks,
        "modes": results,
    }
    (output / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(encode(report))
    return all(checks.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--prompt-key", action="store_true", help="从不回显的终端提示读取凭据"
    )
    args = parser.parse_args()
    output = args.output or ROOT / "runs" / datetime.now(timezone.utc).strftime(
        "d04-%Y%m%dT%H%M%S%fZ"
    )
    api_key = getpass("DeepSeek API key: ") if args.prompt_key else None
    with closing(ChatModel.connect(api_key)) as model:
        return 0 if compare(model, output) else 1


if __name__ == "__main__":
    raise SystemExit(main())
