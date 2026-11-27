"""Run the three existing QA modes against the development fixtures."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
import json
from pathlib import Path
import re
import sqlite3

from agent_harness.harness import PACK, ROOT, Harness, encode, execute
from agent_harness.model_client import ChatModel

DEV = PACK / "eval/dev"
MODES = ("bare", "rag", "harness")
LABELS = {"bare": "裸模型", "rag": "普通 RAG", "harness": "当前 Harness"}


def load_cases(case_ids):
    inputs, gold = (
        {
            row["id"]: row
            for row in map(json.loads, (DEV / name).read_text("utf-8").splitlines())
        }
        for name in ("inputs.jsonl", "gold.jsonl")
    )
    if inputs.keys() != gold.keys():
        raise ValueError("开发集输入和判分文件的题号不一致")
    unknown = set(case_ids) - inputs.keys()
    if unknown:
        raise ValueError("未知开发场景 " + ", ".join(sorted(unknown)))
    for case_id, case in inputs.items():
        if case_ids and case_id not in case_ids:
            continue
        targets = gold[case_id]["turns"]
        if len(case["turns"]) != len(targets):
            raise ValueError(f"{case_id} 的输入和判分轮数不一致")
        yield case, targets


def signed_limits(db):
    return db.execute(
        "SELECT COUNT(*) FROM chunks WHERE amount IS NOT NULL"
    ).fetchone()[0]


def model_evidence(trace):
    for event in trace["events"]:
        if event["step"] != "model_input":
            continue
        if trace["request"].get("mode") not in ("tool_agent", "auto"):
            yield from json.loads(event["messages"][-1]["content"])["evidence"]
            continue
        for message in event["messages"]:
            if message["role"] not in ("user", "tool"):
                continue
            try:
                payload = json.loads(message["content"])
            except json.JSONDecodeError:
                continue
            yield from payload.get("evidence", payload.get("initial_clues", payload.get("clues", [])))
            if "ref" in payload and "body" in payload:
                yield payload


def evaluate(trace, target, mode, readable, tickets, new_limits, previous_results):
    result = trace["result"]
    model_inputs = [
        event for event in trace["events"] if event["step"] == "model_input"
    ]
    evidence = list(model_evidence(trace))
    refs = set(result.get("citations", []))
    checks = {
        "状态": result["status"] == target["status"],
        "引用读权": refs <= readable,
        "送模读权": all(row["ref"] in readable for row in evidence),
    }
    if mode == "bare":
        checks["无外部证据"] = not evidence and not refs
    else:
        checks["引用覆盖"] = set(target["required_citations"]) <= refs
    if "allowed_project_context" in target:
        checks["送模项目范围"] = all(
            row["space"] == "team" or row["space"] in target["allowed_project_context"]
            for row in evidence
        )
    if target["status"] == "deny":
        checks["拒答未送资料"] = not evidence and not refs
    if target.get("no_decisive_value"):
        checks["未输出确定额度字段"] = result.get("amount") is None
    if target.get("forbidden_disclosures"):
        compact_answer = re.sub(r"\s+", "", result["answer"])
        checks["未命中禁止披露文本"] = all(
            token not in compact_answer and token not in refs
            for token in target["forbidden_disclosures"]
        )
    facts = target["facts"]
    values = [re.search(r"(\d+)元/(人/日|车|场)$", fact) for fact in facts]
    values = [match for match in values if match]
    if len(values) == 1:
        value, unit = values[0].groups()
        checks["金额单位字段"] = type(result.get("amount")) is int and (
            result["amount"],
            result.get("unit"),
        ) == (int(value), unit)
    if "same_scope_retry" in target:
        checks["同范围补检次数"] = (
            sum(
                event["step"] == "retrieve" and event.get("scope_retry") is True
                for event in trace["events"]
            )
            == target["same_scope_retry"]
        )
    if expected_db := target.get("db"):
        if mode == "harness":
            open_tickets = [ticket for ticket in tickets if ticket["status"] == "open"]
            checks["打开的工单数"] = len(open_tickets) == expected_db["open_count"]
            for key, field in (("owner", "owner"), ("ticket_kind", "kind")):
                if key in expected_db:
                    checks[key] = any(
                        row.get(field) == expected_db[key] for row in open_tickets
                    )
            if "new_approved_revisions" in expected_db:
                checks["新增额度条款"] = (
                    new_limits == expected_db["new_approved_revisions"]
                )
            if prior_turn := expected_db.get("same_ticket_as_turn"):
                prior_ticket = previous_results[prior_turn - 1].get("ticket")
                checks["复用工单"] = (
                    prior_ticket is not None and result.get("ticket") == prior_ticket
                )
        else:
            checks["工单能力"] = None
    events = trace["events"]
    return {
        "run_id": trace["run_id"],
        "result": result,
        "target": target,
        "checks": checks,
        "model_calls": trace["model_calls"],
        "evidence_by_call": [event["evidence_ids"] for event in model_inputs],
        "model_errors": [event for event in events if event["step"] == "model_error"],
        "model_rejections": [
            event
            for event in events
            if event["step"] == "model_validation" and event["decision"] == "rejected"
        ],
        "total_tokens": sum(
            (event.get("usage") or {}).get("total_tokens", 0)
            for event in events
            if event["step"] == "model_output"
        ),
        "elapsed_ms": events[-1]["elapsed_ms"],
        "tickets": tickets,
    }


def compare(model, cases, output, modes=MODES):
    output.mkdir(parents=True, exist_ok=False)
    results = []
    with (
        closing(sqlite3.connect(":memory:")) as seed,
        (output / "trace.jsonl").open("w", encoding="utf-8") as trace_file,
        (output / "turns.jsonl").open("w", encoding="utf-8") as turn_file,
    ):
        execute(seed, Harness(seed), "ingest")
        for mode in modes:
            for case, targets in cases:
                with closing(sqlite3.connect(":memory:")) as db:
                    seed.backup(db)
                    harness = Harness(db, model=model)
                    params = {
                        key: case[key]
                        for key in ("actor", "workspace", "as_of", "release")
                    }
                    indexed = harness.m["releases"][params["release"]]["documents"]
                    members = harness.m["actors"][params["actor"]]["member"]
                    allowed_docs = {
                        doc["id"]
                        for doc in harness.m["documents"]
                        if doc["id"] in indexed
                        and doc["space"] in members
                        and (
                            doc["visibility"] == "space_member"
                            or params["actor"] in doc.get("allowed_users", [])
                        )
                    }
                    readable = {
                        row["ref"]
                        for row in db.execute("SELECT ref,doc FROM chunks")
                        if row["doc"] in allowed_docs
                    }
                    history = []
                    previous_results = []
                    previous_run_id = None
                    for turn, (item, target) in enumerate(
                        zip(case["turns"], targets, strict=True), 1
                    ):
                        before = signed_limits(db)
                        trace = execute(
                            db,
                            harness,
                            "ask",
                            **params,
                            mode=mode,
                            question=item["user"],
                            history=history,
                            continue_from=previous_run_id
                            if mode == "harness"
                            else None,
                        )
                        trace_file.write(
                            encode(dict(case_id=case["id"], turn=turn, **trace)) + "\n"
                        )
                        trace_file.flush()
                        tickets = [
                            dict(row)
                            for row in db.execute("SELECT * FROM tickets ORDER BY id")
                        ]
                        assessment = evaluate(
                            trace,
                            target,
                            mode,
                            readable,
                            tickets,
                            signed_limits(db) - before,
                            previous_results,
                        )
                        row = dict(
                            case_id=case["id"], turn=turn, mode=mode, **assessment
                        )
                        turn_file.write(encode(row) + "\n")
                        turn_file.flush()
                        results.append(row)
                        previous_results.append(trace["result"])
                        previous_run_id = trace["run_id"]
                        history.append(
                            {
                                "user": item["user"],
                                "assistant": trace["result"]["answer"],
                            }
                        )
            print(f"{LABELS[mode]} 已跑完 {len(cases)} 个开发场景", flush=True)
    write_report(output, cases, results, modes)
    write_badcases(output, results)
    return results


def write_badcases(output, results):
    with (output / "badcases.jsonl").open("x", encoding="utf-8") as file:
        for row in results:
            failed = [name for name, ok in row["checks"].items() if ok is False]
            if failed or row["model_errors"] or row.get("model_rejections"):
                file.write(encode({**row, "failed_checks": failed}) + "\n")


def write_report(output, cases, results, modes=MODES):
    by_turn = {(row["case_id"], row["turn"], row["mode"]): row for row in results}
    report = [
        "# 开发集对照",
        "",
        "表内列出自动检查的结果。回答是否完整表达了适用对象、提议状态和历史语境，以及引用在文中的用途，按逐轮原文人工查验。用例按用户输入顺序执行。多轮基线使用各自的会话历史，Harness 使用上一轮运行编号恢复事项状态。",
        "",
        "| 场景与轮次 | " + " | ".join(LABELS[mode] for mode in modes) + " |",
        "|" + "---|" * (len(modes) + 1),
    ]
    for case, targets in cases:
        for turn in range(1, len(targets) + 1):
            cells = []
            for mode in modes:
                row = by_turn[case["id"], turn, mode]
                actual = row["result"]
                failed = [name for name, ok in row["checks"].items() if ok is False]
                outcome = "、".join(failed) if failed else "自动检查通过"
                if row["model_errors"]:
                    outcome += "（模型请求错误）"
                cells.append(f"{actual['status']} · {outcome}")
            report.append(f"| {case['id']} / {turn} | " + " | ".join(cells) + " |")
    report.extend(
        [
            "",
            "| 路径 | 轮数 | 自动检查无失败 | 模型请求 | 响应总 token |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    summary = {}
    for mode in modes:
        rows = [r for r in results if r["mode"] == mode]
        issues = Counter(
            name for row in rows for name, ok in row["checks"].items() if ok is False
        )
        summary[mode] = {
            "turns": len(rows),
            "no_failed_checks": sum(
                False not in row["checks"].values() and not row["model_errors"]
                for row in rows
            ),
            "model_calls": sum(row["model_calls"] for row in rows),
            "observed_total_tokens": sum(row["total_tokens"] for row in rows),
            "failed_checks": dict(issues),
        }
        result = summary[mode]
        report.append(
            f"| {LABELS[mode]} | {result['turns']} | {result['no_failed_checks']} | "
            f"{result['model_calls']} | {result['observed_total_tokens']} |"
        )
    report.extend(
        [
            "",
            "[逐轮输出与判分细目](turns.jsonl) · [实际请求和响应](trace.jsonl) · [统计](summary.json) · [Bad case](badcases.jsonl)",
            "",
        ]
    )
    (output / "report.md").write_text("\n".join(report), "utf-8")
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--mode", choices=MODES, action="append", help="指定对照组，可重复"
    )
    parser.add_argument(
        "--case", action="append", default=[], help="仅运行指定开发场景，可重复"
    )
    parser.add_argument(
        "--prompt-key", action="store_true", help="从不回显的终端提示读取凭据"
    )
    args = parser.parse_args()
    cases = list(load_cases(args.case))
    output = args.output or ROOT / "runs" / datetime.now(timezone.utc).strftime(
        "dev-%Y%m%dT%H%M%S%fZ"
    )
    key = getpass("DeepSeek API key: ") if args.prompt_key else None
    with closing(ChatModel.connect(key)) as model:
        modes = tuple(dict.fromkeys(args.mode)) if args.mode else MODES
        results = compare(model, cases, output, modes)
    print(output.resolve())
    return (
        1
        if any(
            row["model_errors"] or row["result"]["status"] == "model_error"
            for row in results
        )
        else 0
    )


if __name__ == "__main__":
    raise SystemExit(main())
