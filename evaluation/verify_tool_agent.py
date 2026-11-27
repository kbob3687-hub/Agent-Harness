"""Compare native tool use with frozen BM25 on independent evidence trails."""

import argparse
from contextlib import closing
from getpass import getpass
import importlib
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
from statistics import median
import sys

from agent_harness.harness import Harness, PACK, ROOT, encode, sha
from agent_harness.tool_agent import ToolCallingChatModel
from evaluation.compare_dev import model_evidence
from evaluation.verify_hybrid import regressions
from evaluation.verify_receipt import verify as verify_receipt


AT = "2026-11-22T10:00:00+08:00"
DOCS = (
    (
        "X80",
        "minutes",
        "开票复盘",
        "billing",
        "展位电子发票的修正窗口，以签发单 X81#period 为准。",
    ),
    ("X81", "sop", "税务签批", "period", "蓝签录入后，允许在两个工作日内重开票面。"),
    (
        "X82",
        "minutes",
        "场馆预约复盘",
        "cancel",
        "访客预约取消后的登记位置按表 X83#registry 执行。",
    ),
    ("X83", "sop", "门岗签批", "registry", "离馆记录统一写入紫色异动簿。"),
    (
        "X84",
        "minutes",
        "义工培训纪要",
        "training",
        "志愿者培训缺席如何补学，跟随通知 X85#makeup 的正式口径。",
    ),
    (
        "X85",
        "sop",
        "教务签批",
        "makeup",
        "旷课学员需在下周一前回看课程录像并提交心得。",
    ),
    (
        "X86",
        "minutes",
        "投影设备复盘",
        "loan",
        "投影机借用的押金原件去向查资产交接表。",
    ),
    ("X87", "sop", "资产交接表", "cash", "保证金底单放在黄色财务文件夹。"),
    (
        "X88",
        "sop",
        "交通凭证附则",
        "proof",
        "网约车行程单破损后的替代凭据，需要项目负责人另行签批，当前尚无可执行的补票规则。",
    ),
)
CASES = (
    (
        "A01",
        "跨文档",
        "青禾展位电子发票写错了，修正窗口是多长？",
        "X81#period",
        ("两个工作日",),
        "answer",
    ),
    (
        "A02",
        "跨文档",
        "青禾访客预约取消后，登记到哪里？",
        "X83#registry",
        ("紫色异动簿",),
        "answer",
    ),
    (
        "A03",
        "跨文档",
        "青禾志愿者培训缺席怎么补学？什么时候前完成？",
        "X85#makeup",
        ("下周一", "录像", "心得"),
        "answer",
    ),
    (
        "A04",
        "换词补检",
        "青禾借了台投影机，押金原件收在哪？",
        "X87#cash",
        ("黄色财务文件夹",),
        "answer",
    ),
    (
        "A05",
        "直接回答",
        "青禾场地可退押金找谁批？",
        "Q01#venue",
        ("运营主管",),
        "answer",
    ),
    (
        "A06",
        "缺证",
        "青禾网约车行程单破损，找不到签批的替代凭据，能用截图吗？如果需要请登记补证。",
        "X88#proof",
        (),
        "need_evidence",
    ),
)


def frozen_bm25():
    freeze = ROOT / "runs/blind-freeze-01"
    lock = json.loads((freeze / "runtime-lock.json").read_text("utf-8"))
    for name, expected in lock["runtime"].items():
        if sha((freeze / name).read_bytes()) != expected:
            raise ValueError(f"冻结基线文件改变 {name}")
    package = freeze / "runtime/agent_harness"
    spec = importlib.util.spec_from_file_location(
        "frozen_bm25",
        package / "__init__.py",
        submodule_search_locations=[str(package)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return (
        importlib.import_module("frozen_bm25.harness"),
        importlib.import_module("frozen_bm25.grounded_model").GroundedChatModel,
    )


def make_pack(path):
    shutil.copytree(PACK, path, ignore=shutil.ignore_patterns("eval", "grading"))
    manifest_file = path / "config/manifest.json"
    manifest = json.loads(manifest_file.read_text("utf-8"))
    for doc, kind, title, family, body in DOCS:
        relative = f"corpus/R0/{doc}.md"
        (path / relative).write_text(
            f"# {title}\n\n## {doc}#{family} {title}\n\n{body}\n", "utf-8"
        )
        manifest["documents"].append(
            dict(
                id=doc,
                title=title,
                path=relative,
                space="qinghe",
                owner="林岚",
                source_type=kind,
                recorded_on="2026-11-18",
                visibility="space_member",
                release="R0",
            )
        )
        manifest["releases"]["R0"]["documents"].append(doc)
    manifest_file.write_text(encode(manifest), "utf-8")


def measure(case, mode, task, model, pack, embedder=None):
    case_id, category, question, ref, facts, status = case
    with closing(sqlite3.connect(":memory:")) as db:
        h = task.Harness(db, pack=pack, model=model, embedder=embedder)
        task.execute(db, h, "ingest")
        trace = task.execute(
            db,
            h,
            "ask",
            actor="dual",
            workspace="qinghe",
            question=question,
            as_of=AT,
            release="R0",
            mode=mode,
        )
        ticket = trace["result"].get("ticket")
        linked = [
            r[0]
            for r in db.execute(
                "SELECT ref FROM ticket_evidence WHERE ticket=?", (ticket,)
            )
        ]
    result = trace["result"]
    events = trace["events"]
    accessed = {e["ref"] for e in model_evidence(trace)}
    coverage = {
        "state": result["status"] == status,
        "facts": all(fact in result["answer"] for fact in facts),
        "decisive_citation": ref in result["citations"]
        if status == "answer"
        else result.get("amount") is None,
    }
    steps = [e for e in events if e["step"] == "tool_step"]
    checks = {
        **coverage,
        "scope": all(e["space"] in ("qinghe", "team") for e in model_evidence(trace)),
        "call_budget": len(steps) <= 3,
    }
    if mode == "auto":
        route = next((e["path"] for e in events if e["step"] == "auto_route"), None)
        first_refs = next(
            (e["evidence_ids"] for e in events if e["step"] == "model_input"), []
        )
        if case_id == "A05":
            valid_route = route == "fast"
        elif case_id == "A06":
            valid_route = route == "tool_agent"
        else:
            valid_route = route == "tool_agent" or (
                route == "fast" and ref in first_refs
            )
        checks["auto_route"] = valid_route
        if route == "fast":
            checks["one_request_no_tools"] = trace["model_calls"] == 1 and not steps
    if case_id == "A06" and mode in ("tool_agent", "auto"):
        checks["requested_feedback_filed"] = result.get(
            "owner"
        ) == "林岚" and linked == [ref]
    return dict(
        mode=mode,
        case=case_id,
        category=category,
        checks=checks,
        coverage=all(coverage.values()),
        reached_decisive_evidence=ref in accessed,
        ticket_evidence=linked,
        result=result,
        run_id=trace["run_id"],
        model_calls=trace["model_calls"],
        tool_calls=len(steps),
        elapsed_ms=events[-1]["elapsed_ms"],
        tokens=sum((e.get("usage") or {}).get("total_tokens", 0) for e in events),
    ), trace


def verify(output, key, mode="tool_agent"):
    output.mkdir(parents=True, exist_ok=False)
    pack = output / "pack"
    make_pack(pack)
    (output / "cases.jsonl").write_text(
        "".join(
            encode(
                dict(
                    zip(("id", "category", "question", "ref", "facts", "status"), case)
                )
            )
            + "\n"
            for case in CASES
        ),
        "utf-8",
    )
    baseline, adapter = frozen_bm25()
    current = importlib.import_module("agent_harness.harness")
    embedder = None
    if mode == "auto":
        from agent_harness.embeddings import BgeEmbedder

        embedder = BgeEmbedder()
    records = []
    with (
        closing(adapter.connect(key)) as bm25,
        closing(ToolCallingChatModel.connect(key)) as agent,
        (output / "turns.jsonl").open("w", encoding="utf-8", buffering=1) as turns,
        (output / "trace.jsonl").open("w", encoding="utf-8", buffering=1) as traces,
        (output / "badcases.jsonl").open("w", encoding="utf-8", buffering=1) as bad,
        closing(sqlite3.connect(":memory:")) as db,
    ):
        if bm25.config != agent.config:
            raise ValueError("实验两组必须使用同一模型配置")

        def save(row, trace):
            records.append(row)
            turns.write(encode(row) + "\n")
            if trace:
                traces.write(encode(dict(experiment_case=row["case"], **trace)) + "\n")
            if any(value is False for value in row["checks"].values()):
                bad.write(encode(row) + "\n")
            print(
                row["mode"],
                row["case"],
                row.get("coverage", row.get("checks")),
                flush=True,
            )

        for case in CASES:
            save(*measure(case, "scoped_bm25", baseline, bm25, pack))
            save(*measure(case, mode, current, agent, pack, embedder))
        for row, trace in regressions(
            Harness(db, model=agent, embedder=embedder), mode=mode
        ):
            save(row, trace)
    receipts = verify_receipt(output / "receipts", "tool_agent")
    regress = [r for r in records if r.get("suite") == "regression"]
    stats = {
        "regressions": dict(
            passed=sum(
                all(x is not False for x in r["checks"].values()) for r in regress
            ),
            total=len(regress),
            receipts_pass=receipts,
        )
    }
    for evaluated_mode in ("scoped_bm25", mode):
        rows = [r for r in records if r["mode"] == evaluated_mode and "coverage" in r]
        stats[evaluated_mode] = dict(
            passed=sum(r["coverage"] for r in rows),
            all_applicable_checks=sum(all(r["checks"].values()) for r in rows),
            total=len(rows),
            decisive_evidence=sum(r["reached_decisive_evidence"] for r in rows),
            request_count=sum(r["model_calls"] for r in rows),
            tool_count=sum(r["tool_calls"] for r in rows),
            total_tokens=sum(r["tokens"] for r in rows),
            median_ms=round(median(r["elapsed_ms"] for r in rows), 1),
        )
    (output / "summary.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(stats, flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--prompt-key", action="store_true")
    cli.add_argument("--mode", choices=("tool_agent", "auto"), default="tool_agent")
    args = cli.parse_args()
    verify(
        args.output,
        getpass("DeepSeek API key: ") if args.prompt_key else None,
        args.mode,
    )
