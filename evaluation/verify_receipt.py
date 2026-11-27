"""Verify electronic receipt answers against the signed synthetic procedure."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from agent_harness.harness import Harness, encode, execute


CASES = {
    "D01": ("dual", "qinghe", "青禾交通报销的电子回执具体传到哪里？"),
    "D03": ("y_reader", "yunfan", "云帆餐费电子回执上传后还要交纸本吗？要留下什么？"),
    "改写": ("q_reader", "qinghe", "青禾午餐报销的电子回执要上传到哪儿？"),
    "遗失": ("q_reader", "qinghe", "青禾交通报销的电子回执找不到了，可以用截图代替吗？"),
    "遗失改写": ("q_reader", "qinghe", "青禾路费报销没有电子回执，还能报吗？"),
    "其他费用": ("q_reader", "qinghe", "青禾住宿报销的电子回执要传哪里？"),
    "越权": ("q_reader", "yunfan", "云帆交通报销的电子回执要上传到哪？"),
    "早于签发": ("q_reader", "qinghe", "青禾交通报销的电子回执要上传到哪？"),
}


def verify(output, mode="template"):
    output.mkdir(parents=True, exist_ok=False)
    with closing(sqlite3.connect(output / "snapshot.sqlite3")) as db:
        # An object without generate() makes any accidental model call fail.
        harness = Harness(db, model=object() if mode != "template" else None)
        traces = {"ingest": execute(db, harness, "ingest")}
        for name, (actor, workspace, question) in CASES.items():
            traces[name] = execute(
                db, harness, "ask", actor=actor, workspace=workspace,
                question=question, release="R0", mode=mode,
                as_of="2026-10-31T23:59:59+08:00" if name == "早于签发"
                else "2026-11-22T10:00:00+08:00",
            )
        tickets = [dict(row) for row in db.execute("SELECT * FROM tickets")]
    results = {name: traces[name]["result"] for name in CASES}

    def cites(name, *facts):
        result = results[name]
        return (
            result["status"] == "answer"
            and result["citations"] == ["G02#receipt"]
            and "amount" not in result
            and all(fact in result["answer"] for fact in facts)
            and any(e["step"] == "evidence" and e["ref"] == "G02#receipt"
                    and e["source_sha256"] for e in traces[name]["events"])
        )

    lost = [results[name] for name in ("遗失", "遗失改写")]
    checks = {
        "上传位置": cites("D01", "活动报销单", "附件"),
        "纸本与受理编号": cites("D03", "无需另交纸本", "保留受理编号"),
        "午餐改写未误入额度": cites("改写", "活动报销单", "附件"),
        "遗失时不确认可替代": all(
            r["status"] == "need_evidence" and "代替" not in r["answer"] and not r["citations"]
            for r in lost
        ),
        "Owner补证单复用": (
            len(tickets) == 1
            and tickets[0]["owner"] == "林岚"
            and tickets[0]["kind"] == "supplement"
            and lost[0].get("ticket") == lost[1].get("ticket") == tickets[0]["id"]
        ),
        "不推广到住宿": results["其他费用"]["status"] != "answer" and not results["其他费用"]["citations"],
        "无权限时未检索": results["越权"]["status"] == "deny" and (
            not any(e["step"] in ("retrieve", "evidence") for e in traces["越权"]["events"])
        ),
        "签发前不引用": results["早于签发"]["status"] == "need_evidence" and not results["早于签发"]["citations"],
    }
    (output / "trace.jsonl").write_text(
        "".join(encode(dict(case=name, **trace)) + "\n" for name, trace in traces.items()), "utf-8"
    )
    (output / "result.json").write_text(
        json.dumps(dict(checks=checks, results=results, tickets=tickets), ensure_ascii=False, indent=2) + "\n",
        "utf-8",
    )
    print(f"Receipt checks: {sum(checks.values())}/{len(checks)}")
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--mode", choices=("template", "harness", "tool_agent"), default="template")
    args = parser.parse_args()
    raise SystemExit(0 if verify(args.output, args.mode) else 1)
