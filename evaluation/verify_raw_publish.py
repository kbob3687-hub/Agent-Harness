"""Exercise raw extraction, Owner publication and default auto through the CLI."""

import argparse
from contextlib import closing
from getpass import getpass
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from agent_harness.embeddings import BgeEmbedder
from agent_harness.harness import Harness, ROOT, encode
from agent_harness.tool_agent import ToolCallingChatModel
from evaluation.verify_hybrid import regressions


def verify(output, key):
    output.mkdir(parents=True, exist_ok=False)
    db_path = output / "review.sqlite3"
    fixtures = ROOT / "evaluation/fixtures/raw-ingest"
    sources = [
        fixtures / file
        for file in (
            "巡展工作台产品说明.md",
            "周五复盘随记.txt",
            "撤场群聊摘录.txt",
        )
    ]
    stages = output / "staged"
    env = {**os.environ, "PYTHONUTF8": "1", "DEEPSEEK_API_KEY": key}
    results = {}

    def cli(label, command, *args, refused=False):
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "agent_harness",
                "--db",
                str(db_path),
                command,
                *map(str, args),
            ],
            cwd=ROOT,
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=False,
        )
        if refused:
            if completed.returncode == 0:
                raise AssertionError(f"{label} 应拒绝执行")
            result = {"error": completed.stderr.strip()}
        else:
            completed.check_returncode()
            result = json.loads(completed.stdout)
        results[label] = result
        (output / "cli-results.json").write_text(
            json.dumps(results, ensure_ascii=False, indent=2) + "\n", "utf-8"
        )
        print(label, flush=True)
        return result

    indexed = cli("seed", "ingest")
    assert indexed["status"] == "indexed"
    drafts = cli("extract", "ingest-raw", *sources, "--output", stages)
    assert len(drafts) == 3 and all(d["claims"] for d in drafts)
    for source, draft, space in zip(
        sources, drafts, ("qinghe", "yunfan", "qinghe"), strict=True
    ):
        cli(
            source.stem,
            "review-import",
            "--actor",
            "dual",
            "--workspace",
            space,
            "--source",
            source,
            "--artifact",
            stages / draft["artifact"],
        )
    candidates = cli("review_list", "review-list", "--actor", "dual")["candidates"]
    assert all(c["state"] == "pending" for c in candidates)
    product = next(
        c
        for c in candidates
        if c["source"] == sources[0].name and "360元" in c["quote"]
    )
    chat = next(
        c for c in candidates if c["source"] == sources[2].name and "姜乔" in c["quote"]
    )
    assert chat["extraction"]["effective_candidate"] is None
    id = product["id"]
    for label, actor in (("member_denied", "dual"), ("other_owner_denied", "y_owner")):
        denied = cli(
            label,
            "review-publish",
            "--actor",
            actor,
            "--candidate",
            id,
            "--revision",
            0,
        )
        assert denied["status"] == "deny"
    cli(
        "missing_review_refused",
        "review-publish",
        "--actor",
        "q_owner",
        "--candidate",
        id,
        "--revision",
        0,
        refused=True,
    )
    denied = cli(
        "member_approval_denied",
        "review-approve",
        "--actor",
        "dual",
        "--candidate",
        id,
        "--family",
        "kit",
        "--effective-from",
        "2026-11-29T09:30:00+08:00",
    )
    assert denied["status"] == "deny"

    # Illustrate a human resolving “tomorrow” in a separate candidate.
    fixed = cli(
        "chat_date_corrected",
        "review-approve",
        "--actor",
        "q_owner",
        "--candidate",
        chat["id"],
        "--family",
        "proof",
        "--effective-from",
        "2026-11-28T09:00:00+08:00",
        "--rule-text",
        "青禾遗失电子回执时须由项目负责人核实补交方式，截图不直接视为合格凭证。",
    )
    assert fixed["status"] == "approved" and fixed["effective_from"].startswith(
        "2026-11-28T09:00:00"
    )
    # This candidate remains approved for review demonstration and does not change the 360 元 scenario.
    approved = cli(
        "owner_approved",
        "review-approve",
        "--actor",
        "q_owner",
        "--candidate",
        id,
        "--family",
        "kit",
        "--effective-from",
        "2026-11-29T09:30:00+08:00",
        "--amount",
        360,
        "--unit",
        "场",
    )
    assert approved["status"] == "approved" and approved["replaces"] == "Q01#kit"
    revision = approved["revision"]
    denied = cli(
        "approved_candidate_still_denied",
        "review-publish",
        "--actor",
        "dual",
        "--candidate",
        id,
        "--revision",
        revision,
    )
    assert denied["status"] == "deny"
    published = cli(
        "owner_published",
        "review-publish",
        "--actor",
        "q_owner",
        "--candidate",
        id,
        "--revision",
        revision,
    )
    assert published["status"] == "published"
    ref = published["ref"]
    replay = cli(
        "duplicate_publish",
        "review-publish",
        "--actor",
        "q_owner",
        "--candidate",
        id,
        "--revision",
        revision,
    )
    assert replay["ref"] == ref and replay["release"] == published["release"]

    def ask(label, at, *extra):
        return cli(
            label,
            "ask",
            "--actor",
            "dual",
            "--workspace",
            "qinghe",
            "--as-of",
            at,
            *extra,
            "青禾普通场次的现场物料采购按现行规则每场上限多少？",
        )

    before = ask("auto_before_effective", "2026-11-29T09:29:59+08:00")
    answer = ask("auto_at_effective", "2026-11-29T09:30:00+08:00")
    old = ask(
        "auto_pinned_old_snapshot", "2026-11-29T09:30:00+08:00", "--release", "R0"
    )
    assert before.get("amount") == 300 and ref not in before["citations"]
    assert old.get("amount") == 300 and ref not in old["citations"]
    assert (
        answer.get("amount") == 360
        and answer.get("unit") == "场"
        and ref in answer["citations"]
    )
    origin = next(s for s in answer["sources"] if s["ref"] == ref)
    text = sources[0].read_bytes().decode("utf-8-sig")
    assert text[origin["start"] : origin["end"]] == product["quote"] == origin["quote"]
    with closing(sqlite3.connect(db_path)) as db:
        trace = json.loads(
            db.execute(
                "SELECT data FROM runs WHERE id=?", (answer["run_id"],)
            ).fetchone()[0]
        )
        assert trace["request"]["mode"] == "auto"
        assert any(
            e["step"] == "raw_source" and e["ref"] == ref for e in trace["events"]
        )
        assert (
            db.execute(
                "SELECT count(*) FROM search s JOIN chunks c ON c.id=s.rowid WHERE c.ref=?",
                (ref,),
            ).fetchone()[0]
            == 1
        )
        db_traces = [
            row[0] for row in db.execute("SELECT data FROM runs ORDER BY rowid")
        ]
    (output / "trace.jsonl").write_text(
        "".join(row + "\n" for row in db_traces), "utf-8"
    )
    rows = []
    with (
        closing(ToolCallingChatModel.connect(key)) as model,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        harness = Harness(db, model=model, embedder=BgeEmbedder())
        with (output / "governance-trace.jsonl").open(
            "w", encoding="utf-8", buffering=1
        ) as trace_file:
            for row, trace in regressions(harness, mode="auto"):
                rows.append(row)
                if trace:
                    trace_file.write(encode(trace) + "\n")
                print(row["case"], flush=True)
    (output / "governance-results.jsonl").write_text(
        "".join(encode(row) + "\n" for row in rows), "utf-8"
    )
    passed = sum(
        all(check is not False for check in row["checks"].values()) for row in rows
    )
    summary = {
        "raw_sources": len(sources),
        "published_ref": ref,
        "release": published["release"],
        "answer_run": answer["run_id"],
        "governance_passed": passed,
        "governance_total": len(rows),
    }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", "utf-8")
    print(summary, flush=True)
    return passed == len(rows) == 16


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prompt-key", action="store_true")
    args = parser.parse_args()
    key = (
        getpass("DeepSeek API key: ")
        if args.prompt_key
        else os.environ["DEEPSEEK_API_KEY"]
    )
    raise SystemExit(0 if verify(args.output.resolve(), key) else 1)
