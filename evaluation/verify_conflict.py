"""Verify conflict handling with a development-only source and export evidence."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from agent_harness.harness import PACK, Harness, encode, execute


def verify(output):
    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as tmp:
        pack = Path(tmp)
        shutil.copytree(PACK / "corpus", pack / "corpus")
        (pack / "config").mkdir()
        manifest = json.loads((PACK / "config/manifest.json").read_text("utf-8"))
        manifest["demo_adapter"] = "subsidy"
        manifest["releases"]["R0"]["documents"].append("C99")
        manifest["documents"].append(
            dict(
                id="C99",
                title="开发冲突验证签发单",
                path="corpus/R0/C99.md",
                space="qinghe",
                source_type="sop",
                recorded_on="2026-11-21",
                visibility="space_member",
                release="R0",
            )
        )
        (pack / "config/manifest.json").write_text(encode(manifest), "utf-8")
        (pack / "corpus/R0/C99.md").write_text(
            "# 开发冲突验证签发单\n\n## C99#meal 午餐调标\n\n"
            "青禾正式驻场员工午餐每人每日上限 47 元，本条未替代其他规则。\n",
            "utf-8",
        )
        with closing(sqlite3.connect(output / "snapshot.sqlite3")) as db:
            harness = Harness(db, pack)
            traces = [execute(db, harness, "ingest")]
            traces.extend(
                execute(
                    db,
                    harness,
                    "ask",
                    actor="q_reader",
                    workspace="qinghe",
                    as_of=at,
                    release="R0",
                    question=question,
                )
                for at, question in (
                    ("2026-11-20T10:00:00+08:00", "青禾正式驻场员工午餐每天上限多少？"),
                    ("2026-11-22T10:00:00+08:00", "青禾正式驻场员工午餐每天上限多少？"),
                    ("2026-11-22T10:00:00+08:00", "青禾午餐两份正式规定怎么算？"),
                )
            )
            tickets = [dict(row) for row in db.execute("SELECT * FROM tickets")]
            links = [
                dict(row)
                for row in db.execute("SELECT * FROM ticket_evidence ORDER BY ref")
            ]
            releases = [
                row["name"]
                for row in db.execute("SELECT name FROM releases ORDER BY seq")
            ]

    (output / "trace.jsonl").write_text(
        "".join(encode(t) + "\n" for t in traces), "utf-8"
    )
    before, first, repeated = (trace["result"] for trace in traces[1:])
    refs = ["C99#meal", "Q02#meal"]
    checks = {
        "future_rule_ignored": before["status"] == "answer" and before["amount"] == 40,
        "both_sources_and_values": first["citations"] == refs
        and "47 元/人/日" in first["answer"]
        and "40 元/人/日" in first["answer"],
        "no_decisive_amount": all(
            result["status"] == "conflict" and "amount" not in result
            for result in (first, repeated)
        ),
        "no_model_calls": all(trace["model_calls"] == 0 for trace in traces[1:]),
        "same_ticket": first.get("ticket") == repeated.get("ticket")
        and first.get("ticket") is not None,
        "owner_and_kind": [(t["kind"], t["owner"], t["status"]) for t in tickets]
        == [("confirm", "林岚", "open")],
        "ticket_evidence": links
        == [dict(ticket=first.get("ticket"), ref=ref) for ref in refs],
        "trace_creation_and_reuse": [
            e["decision"]
            for trace in traces
            for e in trace["events"]
            if e["step"] == "conflict_ticket"
        ]
        == ["create", "link_existing"],
        "no_publish": releases == ["R0"],
    }
    result = dict(
        checks=checks,
        tickets=tickets,
        ticket_evidence=links,
        runs=[dict(run_id=t["run_id"], **t["result"]) for t in traces[1:]],
    )
    (output / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(f"Conflict checks: {sum(checks.values())}/{len(checks)}")
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    raise SystemExit(0 if verify(parser.parse_args().output) else 1)
