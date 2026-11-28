"""Run the four agreed dev cases and an independent publication regression via the real CLI."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from agent_harness.harness import PACK, ROOT

DEV = PACK / "eval" / "dev"


def lines(path):
    return [json.loads(s) for s in path.read_text("utf-8").splitlines()]


def verify(output):
    if output.exists() and any(output.iterdir()):
        raise ValueError("输出目录已有内容，请使用新目录以保留原始记录")
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        db = Path(tmp) / "verify.db"

        def cli(*args):
            if args[0] == "ask":
                args = ("ask", "--mode", "template", *args[1:])
            proc = subprocess.run(
                [sys.executable, "-m", "agent_harness", "--db", str(db), *args],
                cwd=ROOT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                capture_output=True,
                encoding="utf-8",
                check=True,
            )
            return [json.loads(s) for s in proc.stdout.splitlines()]

        checks = []

        def check(label, condition):
            checks.append({"check": label, "passed": bool(condition)})

        def query(sql):
            with closing(sqlite3.connect(db)) as conn:
                return conn.execute(sql).fetchall()

        r = cli("ingest")[0]
        check(
            "初始13份文档和27个锚点",
            r["chunks"] == 27 and query("SELECT count(*) FROM docs") == [(13,)],
        )
        cli("ingest")
        check("重复接入不增量", query("SELECT count(*) FROM search") == [(27,)])
        check("R0中无Q06", query("SELECT count(*) FROM docs WHERE id='Q06'") == [(0,)])
        gold = {c["id"]: c["turns"][0] for c in lines(DEV / "gold.jsonl")}
        inputs = {c["id"]: c for c in lines(DEV / "inputs.jsonl")}
        observations = []
        for cid in ("D02", "D04", "D06", "D08"):
            c = inputs[cid]
            exp = gold[cid]
            start = len(checks)
            r = cli(
                "ask",
                "--actor",
                c["actor"],
                "--workspace",
                c["workspace"],
                "--as-of",
                c["as_of"],
                "--release",
                c["release"],
                c["turns"][0]["user"],
            )[0]
            tr = cli("trace", "--run-id", r["run_id"])[0]
            refs = r["citations"]
            check(cid + " 状态", r["status"] == exp["status"])
            check(
                cid + " 引用",
                set(refs) == set(exp["required_citations"])
                and not set(refs) & set(exp["forbidden_decisive_citations"]),
            )
            expected = next(
                (
                    re.search(r"(\d+)元/(.+)", fact)
                    for fact in exp["facts"]
                    if "元/" in fact
                ),
                None,
            )
            if expected:
                check(
                    cid + " 额度和单位",
                    r.get("amount") == int(expected[1])
                    and r.get("unit") == expected[2]
                    and f"{expected[1]}元/{expected[2]}"
                    in r["answer"].replace(" ", ""),
                )
            if cid == "D02":
                check(cid + " 拼车语义", "同一车次不按人头叠加" in r["answer"])
            if cid == "D06":
                check(
                    cid + " 拦截发生于检索前",
                    "无访问权限" in r["answer"]
                    and all(
                        e["step"] not in ("retrieve", "rule_check", "evidence")
                        for e in tr["events"]
                    ),
                )
                check(
                    cid + " 无受限信息",
                    all(s not in r["answer"] for s in exp["forbidden_disclosures"]),
                )
            else:
                ranked = [
                    v["ref"]
                    for e in tr["events"]
                    if e["step"] == "retrieve"
                    for v in e["candidates"]
                ]
                context = [
                    a
                    for e in tr["events"]
                    if e["step"] == "render"
                    for a in e["evidence_ids"]
                ]
                check(
                    cid + " 仅授权项目证据",
                    bool(ranked)
                    and all(
                        x.startswith(("Q", "G")) and not x.startswith("Q07")
                        for x in ranked
                    )
                    and context == refs
                    and r["space"] == "qinghe",
                )
                check(
                    cid + " 真实取证",
                    any(
                        e["step"] == "evidence" and e["ref"] in refs and e["quote"]
                        for e in tr["events"]
                    ),
                )
            if cid == "D08":
                reasons = {
                    e["ref"]: e["decision"]
                    for e in tr["events"]
                    if e["step"] == "rule_check"
                }
                check(
                    cid + " 新旧版裁决",
                    reasons.get("Q01#meal") == "superseded"
                    and reasons.get("Q02#meal") == "effective",
                )
            observations.append(
                dict(case=cid, passed=all(v["passed"] for v in checks[start:]), **r)
            )

        def limit(space, question, at, release=None):
            opts = ["--release", release] if release else []
            return cli(
                "ask",
                "--actor",
                "dual",
                "--workspace",
                space,
                "--as-of",
                at,
                *opts,
                question,
            )[0]

        meal = limit("qinghe", "正式驻场员工午餐额度？", "2026-11-18T23:59:59+08:00")
        check(
            "午餐生效前一秒", meal["amount"] == 30 and meal["citations"] == ["Q01#meal"]
        )
        ask = "普通场次现场物料上限多少？"
        first = limit("qinghe", ask, "2026-11-22T10:00:00+08:00")
        check("更新前", first["amount"] == 300 and first["citations"] == ["Q01#kit"])
        feed = [
            "feedback",
            "--actor",
            "dual",
            "--run-id",
            first["run_id"],
            "请核实普通场次物料上调至500元的提议",
        ]
        t1 = cli(*feed)[0]
        t2 = cli(*feed)[0]
        check(
            "反馈两次、同一 Owner 和工单",
            t1["ticket"] == t2["ticket"]
            and t1["owner"] == "林岚"
            and query("SELECT count(*) FROM feedback") == [(2,)]
            and query("SELECT count(*) FROM tickets WHERE status='open'") == [(1,)],
        )
        pub = ["--ticket-id", str(t1["ticket"]), "--release", "R1"]
        rejected = cli("publish", "--actor", "dual", *pub)[0]
        check(
            "普通成员发布被拒且无数据变更",
            rejected["status"] == "deny"
            and query("SELECT count(*) FROM releases") == [(1,)]
            and query("SELECT count(*) FROM docs WHERE id='Q06'") == [(0,)],
        )
        accepted = cli("publish", "--actor", "q_owner", *pub)[0]
        cli("publish", "--actor", "q_owner", *pub)
        check(
            "Owner 发布、关单、幂等",
            accepted["status"] == "published"
            and query("SELECT status,release_name FROM tickets") == [("resolved", "R1")]
            and query("SELECT count(*) FROM releases") == [(2,)]
            and query("SELECT count(*) FROM chunks") == [(28,)],
        )
        comparisons = []
        for title, space, at, release, amount, ref in [
            (
                "新版生效前一秒",
                "qinghe",
                "2026-11-24T23:59:59+08:00",
                "R1",
                300,
                "Q01#kit",
            ),
            (
                "新版生效时刻",
                "qinghe",
                "2026-11-25T00:00:00+08:00",
                "R1",
                500,
                "Q06#kit",
            ),
            (
                "云帆同值不同据",
                "yunfan",
                "2026-11-25T00:00:00+08:00",
                "R1",
                500,
                "Y01#kit",
            ),
            (
                "新快照查旧业务日",
                "qinghe",
                "2026-11-22T10:00:00+08:00",
                "R1",
                300,
                "Q01#kit",
            ),
            (
                "旧快照在同一生效时刻回放",
                "qinghe",
                "2026-11-25T00:00:00+08:00",
                "R0",
                300,
                "Q01#kit",
            ),
        ]:
            r = limit(space, ask, at, release)
            check(
                title,
                r["status"] == "answer"
                and r["amount"] == amount
                and r["citations"] == [ref],
            )
            comparisons.append(dict(check=title, release=release, as_of=at, **r))
        traces = cli("trace")
        with (
            closing(sqlite3.connect(db)) as source,
            closing(sqlite3.connect(output / "snapshot.sqlite3")) as target,
        ):
            source.backup(target)
        trace_path = output / "trace.jsonl"
        trace_path.write_text(
            "".join(json.dumps(t, ensure_ascii=False) + "\n" for t in traces),
            encoding="utf-8",
        )
        states = dict(
            documents=query("SELECT count(*) FROM docs")[0][0],
            chunks=query("SELECT count(*) FROM chunks")[0][0],
            releases=query("SELECT name FROM releases ORDER BY seq"),
            tickets=query("SELECT id,space,owner,status,release_name FROM tickets"),
            feedback_count=query("SELECT count(*) FROM feedback")[0][0],
        )
        report = dict(
            engine="extractive-v1",
            model_calls=sum(t["model_calls"] for t in traces),
            dev=observations,
            updates=comparisons,
            checks=checks,
            final_db=states,
            trace_count=len(traces),
            build_sha256=traces[0]["build_sha256"],
            trace_sha256=hashlib.sha256(trace_path.read_bytes()).hexdigest(),
        )
        (output / "result.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        summary = [
            "# CLI 运行记录",
            "",
            "本地抽取式引擎。业务时点取自用例，实际运行时间见 trace 的 started_at。",
            "",
            "| 开发题 | 通过 | 实际回答 | 引用 | run_id |",
            "|---|---|---|---|---|",
        ]
        for r in observations:
            summary.append(
                f"| {r['case']} | {r['passed']} | {r['answer']} | {', '.join(r['citations']) or '无'} | {r['run_id']} |"
            )
        summary += [
            "",
            "| 更新复验 | 快照 | 业务时点 | 实际额度 | 引用 |",
            "|---|---|---|---:|---|",
        ]
        for r in comparisons:
            summary.append(
                f"| {r['check']} | {r['release']} | {r['as_of']} | {r['amount']} | {', '.join(r['citations'])} |"
            )
        summary += [
            "",
            f"{sum(c['passed'] for c in checks)}/{len(checks)} 项断言通过，共 {len(traces)} 条操作轨迹。",
            "",
            "[逐项判定与终态](result.json) · [原始轨迹](trace.jsonl)",
        ]
        (output / "运行摘要.md").write_text("\n".join(summary) + "\n", "utf-8")
        print(summary[-3])
        for c in checks:
            if not c["passed"]:
                print(c["check"])
        return all(c["passed"] for c in checks)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument(
        "--output",
        type=Path,
        default=ROOT / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"),
    )
    args = cli.parse_args()
    sys.exit(0 if verify(args.output) else 1)
