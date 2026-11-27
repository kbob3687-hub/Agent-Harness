"""Compare the bare model, RAG and two frozen Harness builds on the holdout set."""

import argparse
from collections import Counter
from contextlib import closing
from getpass import getpass
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import sys

from agent_harness import model_client
from agent_harness.harness import PACK, ROOT, encode, sha
from .compare_dev import evaluate, signed_limits, write_badcases

GROUPS = {"bare": "裸模型", "rag": "普通 RAG", "v1": "Harness V1", "v2": "Harness V2"}
HOLDOUT = PACK / "eval/holdout"


def frozen_build(root, version):
    folder = root / version
    meta = json.loads((folder / "version.json").read_bytes())
    names = ("harness.py", "schema.sql", "model_client.py")
    if (
        meta["version"] != version
        or sha(b"".join((folder / name).read_bytes() for name in names))
        != meta["build_sha256"]
    ):
        raise ValueError(f"{version} 冻结版本哈希不符")
    if (folder / "model_client.py").read_bytes() != (
        Path(model_client.__file__)
    ).read_bytes():
        raise ValueError("共享模型配置源码与冻结版本不一致")
    for path, digest in meta.get("source_sha256", {}).items():
        if sha((PACK / path).read_bytes()) != digest:
            raise ValueError(f"冻结后语料发生变化 {path}")
    spec = importlib.util.spec_from_file_location(
        f"frozen_{version}", folder / "harness.py"
    )
    module = importlib.util.module_from_spec(spec)
    # Original V1/V2 sources import this adapter by its pre-package name.
    had_legacy_module = "model_client" in sys.modules
    legacy_module = sys.modules.get("model_client")
    sys.modules["model_client"] = model_client
    try:
        spec.loader.exec_module(module)
    finally:
        if had_legacy_module:
            sys.modules["model_client"] = legacy_module
        else:
            sys.modules.pop("model_client", None)
    return module, meta["build_sha256"]


def cases_and_hashes(case_ids=()):
    inputs, gold = (
        (HOLDOUT / name).read_bytes() for name in ("inputs.jsonl", "gold.jsonl")
    )
    cases, targets = (
        [json.loads(line) for line in data.splitlines()] for data in (inputs, gold)
    )
    pairs = list(zip(cases, targets, strict=True))
    for case, target in pairs:
        if case["id"] != target["id"] or len(case["turns"]) != len(target["turns"]):
            raise ValueError(f"封存集输入和判分步骤不一致 {case['id']}")
    if case_ids:
        if unknown := set(case_ids) - {case["id"] for case, _ in pairs}:
            raise ValueError("未知封存场景 " + ", ".join(sorted(unknown)))
        pairs = [(case, target) for case, target in pairs if case["id"] in case_ids]
    return pairs, {"input_sha256": sha(inputs), "gold_sha256": sha(gold)}


def readable_refs(harness, actor, release):
    db = harness.db
    members = harness.m["actors"][actor]["member"]
    release_seq = db.execute(
        "SELECT seq FROM releases WHERE name=?", (release,)
    ).fetchone()[0]
    visible = {
        row["id"]
        for row in db.execute(
            "SELECT id FROM docs WHERE release_seq<=?", (release_seq,)
        )
        if (doc := harness.docs[row["id"]])["space"] in members
        and (
            doc["visibility"] == "space_member" or actor in doc.get("allowed_users", [])
        )
    }
    return {
        row["ref"]
        for row in db.execute("SELECT ref,doc FROM chunks")
        if row["doc"] in visible
    }


def ask_checks(trace, target, mode, readable, tickets, past, group):
    row = evaluate(trace, target, mode, readable, tickets, 0, past)
    result, checks = row["result"], row["checks"]
    citations = set(result.get("citations", []))
    refs = {ref for batch in row["evidence_by_call"] for ref in batch}
    if mode != "bare":
        if target.get("any_citation_groups"):
            checks["备选引用覆盖"] = all(
                citations.intersection(options)
                for options in target["any_citation_groups"]
            )
        if target.get("conditional_evidence") and "元" in result["answer"]:
            checks["条件口径引用"] = set(target["conditional_evidence"]) <= citations
    if target.get("no_ticket") and mode == "harness":
        checks["无工单"] = not tickets
    if fixture := target.get("fixture_absent"):
        checks["旧快照证据"] = not any(
            ref.split("#")[0] == fixture for ref in refs | citations
        )
    if decisive := result.get("decisive_citations"):
        checks["定案引用"] = not set(decisive).intersection(
            target.get("forbidden_decisive_citations", [])
        )
    if len(target["facts"]) == 1 and re.search(r"\d+元/单$", target["facts"][0]):
        amount = int(re.search(r"(\d+)元/单$", target["facts"][0])[1])
        checks["金额单位字段"] = (result.get("amount"), result.get("unit")) == (
            amount,
            "单",
        )
    if group in ("bare", "rag") and target.get("same_scope_retry") is not None:
        checks["同范围补检次数"] = None
    return row


def event_checks(trace, target, db, tickets, first_ticket, before, baseline):
    result = trace["result"]
    open_tickets = [ticket for ticket in tickets if ticket["status"] == "open"]
    current_release = db.execute(
        "SELECT name FROM releases ORDER BY seq DESC LIMIT 1"
    ).fetchone()["name"]
    observed = {
        "owner": result.get("owner"),
        "open_count": len(open_tickets),
        "same_ticket": first_ticket is not None
        and first_ticket == result.get("ticket"),
        "denied": result.get("status") == "deny",
        "release": current_release,
        "ticket_status": next(
            (
                ticket["status"]
                for ticket in tickets
                if ticket["id"] == result.get("ticket")
            ),
            None,
        ),
        "new_approved_revisions": signed_limits(db) - before,
    }
    if baseline and any(
        observed[key] != target[key] for key in target if key != "turn"
    ):
        raise ValueError("用于给两组基线同步快照的外部发布步骤失败")
    return {
        "run_id": trace["run_id"],
        "result": result,
        "target": target,
        "observed": observed,
        "checks": {
            key: None if baseline else observed[key] == target[key]
            for key in target
            if key != "turn"
        },
        "model_calls": 0,
        "evidence_by_call": [],
        "model_errors": [],
        "model_rejections": [],
        "total_tokens": 0,
        "elapsed_ms": trace["events"][-1]["elapsed_ms"],
        "tickets": tickets,
    }


def play_case(harness, execute, case, target_case, group):
    db = harness.db
    baseline = group in ("bare", "rag")
    mode = group if baseline else "harness"
    actor, workspace = case["actor"], case["workspace"]
    release = case["release"]
    history, results, turns = [], [], []
    ticket, external_source = None, None

    def call(user, at, mode, replay=False):
        return execute(
            db,
            harness,
            "ask",
            actor=actor,
            workspace=workspace,
            question=user,
            as_of=at,
            release=release,
            mode=mode,
            history=[] if replay else history,
            continue_from=turns[-1]["run_id"]
            if not replay and turns and mode == "harness"
            else None,
        )

    for step, (item, target) in enumerate(
        zip(case["turns"], target_case["turns"], strict=True), 1
    ):
        event, args = item.get("event"), item.get("args", {})
        before = signed_limits(db)
        preceding_ticket = ticket
        if event == "feedback":
            prior = args["target_turn"] - 1
            source = turns[prior]["run_id"]
            if baseline:
                if external_source is None:
                    original = case["turns"][prior]
                    external_source = call(
                        original["user"],
                        original.get("as_of", case["as_of"]),
                        "template",
                        replay=True,
                    )
                source = external_source["run_id"]
            trace = execute(
                db,
                harness,
                "feedback",
                actor=actor,
                run_id=source,
                proposal=args["proposal"],
            )
            ticket = trace["result"]["ticket"]
        elif event == "publish":
            intended = harness.docs[args["fixture"]]["release"]
            if (
                "at" in args
                and args["at"] != harness.m["releases"][intended]["recorded_at"]
            ):
                raise ValueError("发布事件时间与冻结快照不一致")
            trace = execute(
                db,
                harness,
                "publish",
                actor=args["actor"],
                ticket_id=ticket,
                release=intended,
            )
            if trace["result"]["status"] == "published":
                release = trace["result"]["release"]
        elif event == "replay":
            prior = case["turns"][args["target_turn"] - 1]
            release = args["release"]
            if actor != args["actor"]:
                raise ValueError("回放身份与原问题不一致")
            trace = call(
                prior["user"], prior.get("as_of", case["as_of"]), mode, replay=True
            )
        else:
            if event:
                raise ValueError(f"未知评测动作 {event}")
            trace = call(item["user"], item.get("as_of", case["as_of"]), mode)
            history.append(
                {"user": item["user"], "assistant": trace["result"]["answer"]}
            )
        tickets = [dict(row) for row in db.execute("SELECT * FROM tickets ORDER BY id")]
        if event in ("feedback", "publish"):
            row = event_checks(
                trace, target, db, tickets, preceding_ticket, before, baseline
            )
        else:
            row = ask_checks(
                trace,
                target,
                mode,
                readable_refs(harness, actor, release),
                tickets,
                results,
                group,
            )
        row.update(
            mode=group,
            case_id=case["id"],
            turn=step,
            category=target_case["category"],
            event=event,
            release=release,
        )
        results.append(trace["result"])
        turns.append(row)
        record = dict(case_id=case["id"], turn=step, group=group, **trace)
        if baseline and event == "feedback" and external_source is not None:
            record["external_source_run"] = external_source
        yield row, record


def passed(row):
    return (
        False not in row["checks"].values()
        and not row["model_errors"]
        and row["result"]["status"] != "model_error"
    )


def write_report(output, pairs, results, provenance):
    lookup = {(r["mode"], r["case_id"], r["turn"]): r for r in results}
    summary = {}
    per_case = {}
    lines = [
        "# 封存集四组自动验收",
        "",
        "场景通过要求所有适用的自动检查通过。金额或权限等结构化检查可复跑，完整业务事实和引用用途仍须结合原文判定。",
        "两组基线通过外部事件同步知识快照，工单与发布动作记为 N/A。模型调用数据按各路径实际请求统计。",
        "",
        "| 场景 | 裸模型 | 普通 RAG | Harness V1 | Harness V2 |",
        "|---|---|---|---|---|",
    ]
    for group, label in GROUPS.items():
        rows = [r for r in results if r["mode"] == group]
        per_case[group] = {
            case["id"]: all(
                passed(lookup[group, case["id"], turn])
                for turn in range(1, len(case["turns"]) + 1)
            )
            for case, _ in pairs
        }
        categories = Counter(target["category"] for _, target in pairs)
        summary[group] = {
            "scenarios": len(pairs),
            "scenarios_without_auto_failures": sum(per_case[group].values()),
            "steps": len(rows),
            "steps_without_auto_failures": sum(map(passed, rows)),
            "model_calls": sum(r["model_calls"] for r in rows),
            "observed_total_tokens": sum(r["total_tokens"] for r in rows),
            "unauthorized_payloads": sum(
                r["checks"].get("送模读权") is False for r in rows
            ),
            "category_counts": {
                cat: {
                    "total": count,
                    "without_auto_failures": sum(
                        per_case[group][c["id"]]
                        for c, t in pairs
                        if t["category"] == cat
                    ),
                }
                for cat, count in categories.items()
            },
        }
    for case, target in pairs:
        cid = case["id"]
        cells = []
        for group in GROUPS:
            failed = [
                f"{turn}轮 {lookup[group, cid, turn]['result']['status']}"
                for turn in range(1, len(case["turns"]) + 1)
                if not passed(lookup[group, cid, turn])
            ]
            cells.append("、".join(failed) if failed else "自动检查通过")
        lines.append(f"| {cid} · {target['category']} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "| 组别 | 场景通过/总数 | 轮次通过/总数 | 模型请求 | 响应总 token |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for group, label in GROUPS.items():
        s = summary[group]
        lines.append(
            f"| {label} | {s['scenarios_without_auto_failures']}/{s['scenarios']} | {s['steps_without_auto_failures']}/{s['steps']} | {s['model_calls']} | {s['observed_total_tokens']} |"
        )
    old, new = (per_case[v] for v in ("v1", "v2"))
    paired = {
        "fixed": [cid for cid in old if not old[cid] and new[cid]],
        "regressed": [cid for cid in old if old[cid] and not new[cid]],
        "unchanged": [cid for cid in old if old[cid] == new[cid]],
    }
    lines.extend(
        [
            "",
            f"V1 到 V2 的场景级自动结果为修复 {len(paired['fixed'])} 个、退化 {len(paired['regressed'])} 个、结果相同 {len(paired['unchanged'])} 个。",
            "",
            "[逐轮结果](turns.jsonl) · [原始轨迹](trace.jsonl) · [Bad case](badcases.jsonl) · [统计和冻结哈希](summary.json)",
            "",
        ]
    )
    (output / "report.md").write_text("\n".join(lines), "utf-8")
    (output / "summary.json").write_text(
        json.dumps(
            dict(provenance=provenance, groups=summary, v1_to_v2=paired),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        "utf-8",
    )


def compare(model, builds, hashes, output, case_ids=()):
    pairs, datasets = cases_and_hashes(case_ids)
    output.mkdir(parents=True, exist_ok=False)
    results = []
    with (
        (output / "trace.jsonl").open("w", encoding="utf-8") as trace_file,
        (output / "turns.jsonl").open("w", encoding="utf-8") as turns_file,
    ):
        for group, label in GROUPS.items():
            build = builds["v2" if group == "v2" else "v1"]
            with closing(sqlite3.connect(":memory:")) as seed:
                build.execute(seed, build.Harness(seed, pack=PACK), "ingest")
                for case, target in pairs:
                    with closing(sqlite3.connect(":memory:")) as db:
                        seed.backup(db)
                        h = build.Harness(db, pack=PACK, model=model)
                        for row, trace in play_case(
                            h, build.execute, case, target, group
                        ):
                            trace_file.write(encode(trace) + "\n")
                            turns_file.write(encode(row) + "\n")
                            trace_file.flush()
                            turns_file.flush()
                            results.append(row)
            print(f"{label} 已跑完 {len(pairs)} 个封存场景", flush=True)
    write_badcases(output, results)
    write_report(
        output,
        pairs,
        results,
        {**datasets, "build_sha256": hashes, "model_config": model.config},
    )
    return not any(
        r["model_errors"] or r["result"]["status"] == "model_error" for r in results
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frozen", type=Path, default=ROOT / "runs/eval-frozen")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--case", action="append", default=[], help="指定复跑的封存场景，可重复"
    )
    parser.add_argument("--prompt-key", action="store_true")
    args = parser.parse_args()
    builds, hashes = {}, {}
    for version in ("v1", "v2"):
        builds[version], hashes[version] = frozen_build(args.frozen, version)
    key = getpass("DeepSeek API key: ") if args.prompt_key else None
    with closing(model_client.ChatModel.connect(key)) as model:
        if model.config["model"] != "deepseek-flash":
            raise ValueError("封存对照必须使用开发阶段冻结的 deepseek-flash 配置")
        return 0 if compare(model, builds, hashes, args.output, args.case) else 1


if __name__ == "__main__":
    raise SystemExit(main())
