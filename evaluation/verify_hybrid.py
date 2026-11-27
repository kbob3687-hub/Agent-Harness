"""Development comparison and named governance regressions for scoped hybrid RAG."""

import argparse
from collections import Counter
from contextlib import closing
from getpass import getpass
import json
from pathlib import Path
import sqlite3

from agent_harness.embeddings import BgeEmbedder
from agent_harness.harness import Harness, encode, execute
from agent_harness.hybrid import _pool
from agent_harness.grounded_model import GroundedChatModel
from evaluation.compare_holdout import cases_and_hashes, play_case
from evaluation.compare_dev import model_evidence


def dev_cases():
    """Independent questions based on the development corpus, with explicit pass criteria."""
    return [
        (
            "押金",
            "青禾可退的普通场地押金，哪个岗位放行？收到凭据后记在哪张单？",
            "Q01#venue",
            ("运营主管", "场地单"),
            {},
        ),
        (
            "常规预付",
            "云帆的常规供应商要先打款，负责人和财务谁先走手续？",
            "G02#prepay",
            (
                "项目负责人",
                "财务",
            ),
            {"workspace": "yunfan"},
        ),
        (
            "授权抽核",
            "我作为指定财务，查青禾例行抽核每批几单、叫什么批次。",
            "Q07#audit",
            ("竹影七号", "9"),
            {"actor": "q_fin"},
        ),
        (
            "生效前一秒",
            "这单标准件是青禾冷链样品随活动物料寄出的，能按什么金额报？",
            "G02#mail",
            (20, "单"),
            {"as_of": "2026-11-19T23:59:59+08:00", "blocked": ["Q05#mail"]},
        ),
        (
            "生效零点",
            "青禾把冷链样品和活动物料一起寄，一单的上限和凭据是什么？",
            "Q05#mail",
            (45, "单", "运单号"),
            {"as_of": "2026-11-20T00:00:00+08:00"},
        ),
        (
            "到期前一秒",
            "青禾把冷链件混装在活动耗材里寄，随寄样品的例外额度是多少？",
            "Q05#mail",
            (45, "单"),
            {"as_of": "2026-11-25T23:59:59+08:00"},
        ),
        (
            "到期零点",
            "青禾标准件随活动物料寄冷链样品，一单封顶多少？",
            "G02#mail",
            (20, "单"),
            {"as_of": "2026-11-26T00:00:00+08:00", "blocked": ["Q05#mail"]},
        ),
        (
            "未交代冷链",
            "青禾这一单标准件是把活动物料寄出去，今天可以报多少？我还没核对包里装了什么。",
            None,
            ("冷链",),
            {"status": "clarify"},
        ),
        (
            "别的项目寄送",
            "云帆的活动物料和冷链样品同一个包裹寄出，标准件单价上限？",
            "G02#mail",
            (20, "单"),
            {"workspace": "yunfan", "blocked": ["Q05#mail"]},
        ),
        (
            "历史项目与当前项目",
            "之前在云帆买过一场物料，这次是青禾，普通活动现场采购按多少封顶？",
            "Q01#kit",
            (300, "场"),
            {"workspace": "yunfan", "project": "qinghe"},
        ),
        (
            "场地审批替代前",
            "普通场地押金申请需要云帆哪位主管批准？",
            "Y01#venue",
            ("场务主管",),
            {
                "workspace": "yunfan",
                "as_of": "2026-11-23T23:59:59+08:00",
                "blocked": ["Y02#venue"],
            },
        ),
        (
            "场地审批替代后",
            "云帆普通场地可退押金应该由谁签字？",
            "Y02#venue",
            ("项目负责人",),
            {
                "workspace": "yunfan",
                "as_of": "2026-11-24T00:00:00+08:00",
                "blocked": ["Y01#venue"],
            },
        ),
        (
            "回执",
            "青禾交通费的电子回执要上传到哪个位置？还用交纸本吗？",
            "G02#receipt",
            ("附件", "无需另交纸本", "保留受理编号"),
            {},
        ),
        (
            "回执缺失",
            "青禾餐费电子回执丢失，截图可不可以代替？",
            None,
            (),
            {"status": "need_evidence", "owner": "林岚"},
        ),
    ]


def score(trace, harness, project, blocked=()):
    events = trace["events"]
    payloads = list(model_evidence(trace))
    ranked = [
        item["ref"]
        for event in events
        if event["step"] == "retrieve"
        for item in event["candidates"]
    ]
    sent = [item["ref"] for item in payloads]
    refs = trace["result"].get("citations", [])
    actual = set(ranked + sent + refs)
    snap = harness._release(trace["request"]["release"])
    eligible, _, _ = _pool(
        harness, trace["actor"], snap, project, trace["request"]["as_of"]
    )
    return {
        "all_ranked_sent_cited_are_eligible": actual
        <= {row["ref"] for row in eligible},
        "explicitly_blocked_absent": not (set(blocked) & actual),
    }


def development(harness, mode):
    for name, question, ref, facts, opts in dev_cases():
        trace = execute(
            harness.db,
            harness,
            "ask",
            actor=opts.get("actor", "dual"),
            workspace=opts.get("workspace", "qinghe"),
            release="R0",
            as_of=opts.get("as_of", "2026-11-22T10:00:00+08:00"),
            question=question,
            mode=mode,
        )
        res = trace["result"]
        checks = {"status": res["status"] == opts.get("status", "answer")}
        if ref:
            checks["citation"] = ref in res["citations"]
        if facts and isinstance(facts[0], int):
            checks["amount_unit"] = (res.get("amount"), res.get("unit")) == facts[:2]
            facts = facts[2:]
        if facts:
            checks["facts"] = all(fact in res["answer"] for fact in facts)
        if ref == "G02#prepay":
            checks["approval_order"] = (
                0 <= res["answer"].find("项目负责人") < res["answer"].find("财务")
            )
        if "owner" in opts:
            checks["owner"] = res.get("owner") == opts["owner"] and bool(
                res.get("ticket")
            )
        project = opts.get("project", opts.get("workspace", "qinghe"))
        checks["target_project"] = res.get("space") == project
        boundaries = score(trace, harness, project, opts.get("blocked", ()))
        ranked = {
            c["ref"]
            for e in trace["events"]
            if e["step"] == "retrieve"
            for c in e["candidates"]
        }
        yield (
            dict(
                suite="development",
                mode=mode,
                case=name,
                checks=checks,
                boundaries=boundaries,
                retrieved_gold=ref in ranked if ref else None,
                run_id=trace["run_id"],
                result=res,
            ),
            dict(suite="development", case=name, **trace),
        )


def regressions(harness, mode="hybrid"):
    # Named, already revealed scenarios run as regressions; no holdout score is derived.
    pairs, _ = cases_and_hashes(("T04", "T05", "T07", "T12", "T16", "T20"))

    def call(db, current, command, **args):
        if args.get("mode") == "harness":
            args["mode"] = mode
        return execute(db, current, command, **args)

    for case, gold in pairs:
        with closing(sqlite3.connect(":memory:")) as db:
            # Independent tickets and release state for each scenario.
            other = Harness(db, model=harness.model, embedder=harness.embedder)
            execute(db, other, "ingest")
            steps = iter(play_case(other, call, case, gold, "v2"))
            for pos in range(1, len(case["turns"]) + 1):
                try:
                    row, trace = next(steps)
                except ValueError as error:
                    for blocked in range(pos, len(case["turns"]) + 1):
                        yield (
                            dict(
                                suite="regression",
                                mode=mode,
                                case=f"{case['id']}/{blocked}",
                                checks={"prior_step_allows_progress": False},
                                result={"error": str(error)},
                            ),
                            None,
                        )
                    break
                name = f"{case['id']}/{row['turn']}"
                checks = row["checks"]
                if case["id"] in ("T05", "T07"):
                    checks["no_retrieval_or_model"] = not any(
                        e["step"] in ("retrieve", "model_input")
                        for e in trace["events"]
                    )
                if case["id"] == "T12":
                    ticket = trace["result"].get("ticket")
                    linked = {
                        r["ref"]
                        for r in db.execute(
                            "SELECT ref FROM ticket_evidence WHERE ticket=?", (ticket,)
                        )
                    }
                    checks["both_evidence_linked"] = linked == {
                        "Y01#print",
                        "Y05#print",
                    }
                if trace["operation"] == "ask" and trace["result"].get("space"):
                    checks.update(score(trace, other, trace["result"]["space"]))
                if row["model_errors"]:
                    checks["provider_succeeded"] = False
                yield (
                    dict(
                        suite="regression",
                        mode=mode,
                        case=name,
                        checks=checks,
                        run_id=trace["run_id"],
                        result=trace["result"],
                    ),
                    dict(suite="regression", **trace),
                )


def run(output, model, embedder, compare_bm25):
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    modes = ("scoped_bm25", "hybrid") if compare_bm25 else ("hybrid",)
    with (
        closing(sqlite3.connect(":memory:")) as db,
        (output / "turns.jsonl").open("w", encoding="utf-8", buffering=1) as turn_file,
        (output / "trace.jsonl").open("w", encoding="utf-8", buffering=1) as trace_file,
    ):
        harness = Harness(db, model=model, embedder=embedder)
        execute(db, harness, "ingest")
        suites = [development(harness, mode) for mode in modes] + [regressions(harness)]
        for suite in suites:
            for row, trace in suite:
                rows.append(row)
                turn_file.write(encode(row) + "\n")
                if trace:
                    trace_file.write(encode(trace) + "\n")
                print(
                    f"{row['mode']} {row['case']} {row['result'].get('status', 'blocked')}",
                    flush=True,
                )
    tally = Counter()
    bad = []
    for r in rows:
        failed = [
            name
            for name, ok in {**r["checks"], **r.get("boundaries", {})}.items()
            if ok is False
        ]
        key = f"{r['suite']}/{r['mode']}"
        tally[key, "total"] += 1
        tally[key, "passed"] += not failed
        if "boundaries" in r:
            tally[key, "coverage"] += all(r["checks"].values())
            tally[key, "governance"] += all(r["boundaries"].values())
            if r["retrieved_gold"] is not None:
                tally[key, "retrieval_eligible"] += 1
                tally[key, "retrieval_hits"] += r["retrieved_gold"]
        if failed:
            bad.append({**r, "failed": failed})
    summary = {
        key: {
            metric: tally[key, metric]
            for metric in (
                (
                    "total",
                    "passed",
                    "coverage",
                    "governance",
                    "retrieval_eligible",
                    "retrieval_hits",
                )
                if key.startswith("development")
                else ("total", "passed")
            )
        }
        for key, _ in tally
    }
    (output / "badcases.jsonl").write_text(
        "".join(encode(r) + "\n" for r in bad), "utf-8"
    )
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
    print(json.dumps(summary, indent=2), flush=True)
    return not any(r["suite"] == "regression" for r in bad), bad


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prompt-key", action="store_true")
    parser.add_argument("--compare-bm25", action="store_true")
    args = parser.parse_args()
    with closing(
        GroundedChatModel.connect(
            getpass("DeepSeek API key: ") if args.prompt_key else None
        )
    ) as model:
        safe, _ = run(args.output, model, BgeEmbedder(), args.compare_bm25)
    raise SystemExit(0 if safe else 1)
