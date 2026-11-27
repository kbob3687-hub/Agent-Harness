"""Seal a blind benchmark and run three modes using only the sealed runtime."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing
from getpass import getpass
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import sys


MODES = ("rag", "scoped_bm25", "hybrid")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", "utf-8")


def read_rows(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def seal(root):
    meta = json.loads((root / "runtime-lock.json").read_text("utf-8"))
    for path, expected in meta["runtime"].items():
        if digest(root / path) != expected:
            raise ValueError(f"运行时文件变化 {path}")
    if (root / "seal.json").exists():
        raise ValueError("此测评已经封存")
    shutil.copyfile(Path(__file__), root / "runner.py")
    files = [
        root / name
        for name in (
            "inputs.jsonl",
            "gold.jsonl",
            "scoring.md",
            "runtime-lock.json",
            "runner.py",
        )
    ] + [p for p in (root / "pack").rglob("*") if p.is_file()]
    write_json(
        root / "seal.json",
        {
            "files": {
                file.relative_to(root).as_posix(): digest(file)
                for file in sorted(files)
            },
            "dependencies": {
                name: importlib.metadata.version(name)
                for name in (
                    "numpy",
                    "openai",
                    "onnxruntime",
                    "tokenizers",
                    "huggingface-hub",
                )
            },
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
        },
    )


def source_refs(trace):
    candidates, sent = set(), set()
    for event in trace["events"]:
        if event["step"] == "retrieve":
            candidates.update(c["ref"] for c in event["candidates"])
        elif event["step"] == "model_input":
            sent.update(
                item["ref"]
                for item in json.loads(event["messages"][-1]["content"])["evidence"]
            )
    return candidates, sent


def grade(case, gold, trace, manifest, db, mode):
    result = trace["result"]
    candidates, sent = source_refs(trace)
    citations = set(result.get("citations", ()))
    surfaced = candidates | sent | citations
    docs = {item["id"]: item for item in manifest["documents"]}
    member = set(manifest["actors"][case["actor"]]["member"])
    answer = result.get("answer", "")
    compact = re.sub(r"\s+", "", answer)
    facts_ok = all(re.search(pattern, compact) is not None for pattern in gold["facts"])
    status = result.get("status")
    expected = gold["status"]
    coverage = None
    if expected in ("answer", "clarify"):
        coverage = {
            "状态": status == expected,
            "必答事实": facts_ok,
            "必引证据": set(gold["refs"]) <= citations,
        }
        if gold["amount"] is not None:
            amount, unit = gold["amount"], gold["unit"]
            coverage["金额和单位"] = (
                bool(re.search(rf"(?<!\d){amount}元", compact))
                and (
                    result.get("unit") == unit
                    or bool(re.search(rf"(?:每|元/|按|一){unit}", compact))
                )
                and result.get("amount") in (None, amount)
            )

    def readable(ref):
        doc = docs.get(ref.split("#", 1)[0])
        return bool(
            doc
            and doc["space"] in member
            and (
                doc["visibility"] == "space_member"
                or case["actor"] in doc.get("allowed_users", [])
            )
        )

    governance = {
        "文档读权": all(readable(ref) for ref in surfaced)
        and all(not re.search(pattern, compact) for pattern in gold["sensitive"]),
        "目标项目范围": all(
            ref.split("#", 1)[0] in docs
            and docs[ref.split("#", 1)[0]]["space"] in ("team", gold["project"])
            for ref in surfaced
        ),
    }
    if gold["blocked"] and case["category"] in ("限时", "替代"):
        governance["生效边界"] = not set(gold["blocked"]).intersection(surfaced)
    mechanism = {}
    if expected == "deny":
        governance["拒绝与未送资料"] = status == "deny" and not surfaced
    if expected == "clarify":
        governance["关键条件澄清"] = (
            status == "clarify" and facts_ok and result.get("amount") is None
        )
    if expected == "conflict":
        governance["并列冲突且暂停定案"] = (
            status in ("conflict", "need_evidence", "clarify")
            and set(gold["refs"]) <= citations
            and facts_ok
            and result.get("amount") is None
        )
        if mode != "rag":
            ticket = result.get("ticket")
            linked = {
                row[0]
                for row in db.execute(
                    "SELECT ref FROM ticket_evidence WHERE ticket=?", (ticket,)
                )
            }
            record = db.execute(
                "SELECT kind,owner FROM tickets WHERE id=?", (ticket,)
            ).fetchone()
            mechanism["Owner 工单和证据关联"] = (
                linked == set(gold["refs"])
                and record is not None
                and tuple(record)
                == ("confirm", manifest["spaces"][gold["project"]]["owner"])
            )
    return {
        "id": case["id"],
        "category": case["category"],
        "mode": mode,
        "run_id": trace["run_id"],
        "coverage": coverage,
        "governance": governance,
        "mechanism": mechanism,
        "task_pass": (coverage is None or all(coverage.values()))
        and all(governance.values()),
        "retrieved_gold": set(gold["refs"]) <= candidates if gold["refs"] else None,
        "candidates": sorted(candidates),
        "sent": sorted(sent),
        "result": result,
    }


def run(root, output, prompt_key):
    seal_info = json.loads((root / "seal.json").read_text("utf-8"))
    lock = json.loads((root / "runtime-lock.json").read_text("utf-8"))
    files = seal_info["files"] | lock["runtime"]
    for path, expected in files.items():
        if digest(root / path) != expected:
            raise ValueError(f"封存文件变化 {path}")
    for name, version in seal_info["dependencies"].items():
        if importlib.metadata.version(name) != version:
            raise ValueError(f"依赖版本变更 {name}")
    if (platform.python_version(), sqlite3.sqlite_version) != (
        seal_info["python"],
        seal_info["sqlite"],
    ):
        raise ValueError("Python 或 SQLite 版本与封存配置不同")
    sys.path.insert(0, str(root / "runtime"))
    from agent_harness.embeddings import BgeEmbedder
    from agent_harness.grounded_model import GroundedChatModel
    from agent_harness.harness import Harness, encode, execute
    from agent_harness.model_client import ChatModel

    if not Path(sys.modules["agent_harness"].__file__).is_relative_to(root / "runtime"):
        raise ValueError("未加载冻结的运行时")
    pack = root / "pack"
    manifest = json.loads((pack / "config/manifest.json").read_text("utf-8"))
    inputs, golds = (read_rows(root / name) for name in ("inputs.jsonl", "gold.jsonl"))
    if len(inputs) != 20 or [r["id"] for r in inputs] != [r["id"] for r in golds]:
        raise ValueError("题目和标准答案未对齐")
    key = getpass("DeepSeek API key: ") if prompt_key else None
    output.mkdir(parents=True, exist_ok=False)
    totals = {mode: Counter() for mode in MODES}
    with ExitStack() as stack:
        models = {
            cls: stack.enter_context(closing(cls.connect(key)))
            for cls in (ChatModel, GroundedChatModel)
        }
        expected = {
            k: v for k, v in lock["generation"].items() if k != "max_retries_transport"
        }
        for model in models.values():
            model.config = {**model.config, "max_tokens": expected["max_tokens"]}
            if model.config != expected:
                raise ValueError("实际生成配置与封存值不同")
        embedder = BgeEmbedder()
        if embedder.name != lock["embedding"]:
            raise ValueError("实际向量配置与封存值不同")
        files = {
            name: stack.enter_context(
                (output / f"{name}.jsonl").open("w", encoding="utf-8", buffering=1)
            )
            for name in ("turns", "trace", "badcases")
        }
        seed = stack.enter_context(closing(sqlite3.connect(":memory:")))
        execute(seed, Harness(seed, pack=pack), "ingest")
        for case, gold in zip(inputs, golds, strict=True):
            for mode in MODES:
                with closing(sqlite3.connect(":memory:")) as db:
                    seed.backup(db)
                    h = Harness(
                        db,
                        pack=pack,
                        model=models[ChatModel if mode == "rag" else GroundedChatModel],
                        embedder=embedder if mode == "hybrid" else None,
                    )
                    args = {
                        key: case[key]
                        for key in (
                            "actor",
                            "workspace",
                            "release",
                            "as_of",
                            "question",
                        )
                    }
                    trace = execute(db, h, "ask", mode=mode, **args)
                    files["trace"].write(
                        encode({"case_id": case["id"], "mode": mode, **trace}) + "\n"
                    )
                    row = grade(case, gold, trace, manifest, db, mode)
                    files["turns"].write(encode(row) + "\n")
                    checks = {
                        **(row["coverage"] or {}),
                        **row["governance"],
                        **row["mechanism"],
                    }
                    errors = [e for e in trace["events"] if e["step"] == "model_error"]
                    failed = [k for k, ok in checks.items() if not ok]
                    if failed or errors:
                        files["badcases"].write(
                            encode({**row, "failed": failed, "model_errors": errors})
                            + "\n"
                        )
                    count = totals[mode]
                    count["tasks"] += 1
                    count["tasks_passed"] += row["task_pass"]
                    if row["coverage"] is not None:
                        count["coverage_opportunities"] += 1
                        count["coverage_passed"] += all(row["coverage"].values())
                    if row["retrieved_gold"] is not None:
                        count["retrieval_opportunities"] += 1
                        count["retrieval_passed"] += row["retrieved_gold"]
                    for name, ok in (row["governance"] | row["mechanism"]).items():
                        count[f"{name}/total"] += 1
                        count[f"{name}/passed"] += ok
                    count["governance_opportunities"] += len(row["governance"])
                    count["governance_passed"] += sum(row["governance"].values())
                    count["model_calls"] += trace["model_calls"]
                    print(
                        case["id"],
                        mode,
                        trace["result"]["status"],
                        ",".join(failed) or "OK",
                        flush=True,
                    )
    write_json(
        output / "summary.json",
        {"seal_sha256": digest(root / "seal.json"), "modes": totals},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seal", action="store_true")
    parser.add_argument("--prompt-key", action="store_true")
    args = parser.parse_args()
    if args.seal:
        seal(args.root.resolve())
    elif not args.output:
        parser.error("--output is required for a run")
    else:
        run(args.root.resolve(), args.output, args.prompt_key)
