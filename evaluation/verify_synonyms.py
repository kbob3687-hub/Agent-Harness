"""Paired BM25 and BGE ablation on eight predeclared colloquial questions."""

import argparse
from contextlib import closing
from getpass import getpass
import json
from pathlib import Path
import re
import sqlite3
from statistics import median
from time import perf_counter

from agent_harness.embeddings import BgeEmbedder
from agent_harness.grounded_model import GroundedChatModel
from agent_harness.harness import Harness, Trace, encode, execute, instant, sha
from agent_harness.hybrid import _pool, _retrieve


AT = "2026-11-22T10:00:00+08:00"
CASES = (
    (
        "S01",
        "qinghe",
        "dual",
        "吃工作饭的票是手机上的，往报销页面哪个格子里放？点完提交要记下哪个号码？",
        "G02#receipt",
        ("附件", "受理编号"),
    ),
    (
        "S02",
        "yunfan",
        "dual",
        "活动包裹走快递，普件一票最多能走多少，拿什么去结账？",
        "G02#mail",
        ("20元", "运单号"),
    ),
    (
        "S03",
        "qinghe",
        "dual",
        "租地方先压一笔、到时候能拿回来的钱，找哪位点头？给我的条子夹哪里？",
        "Q01#venue",
        ("运营主管", "场地单"),
    ),
    (
        "S04",
        "qinghe",
        "dual",
        "长期给我们供货的那家要先打钱，谁先点头，之后转给谁？",
        "G02#prepay",
        ("项目负责人.*财务",),
    ),
    (
        "S05",
        "yunfan",
        "dual",
        "活干完已很晚，几个人同坐一辆出租的回去，那一趟最高能走多少钱？",
        "Y01#ride",
        ("100元", "车"),
    ),
    (
        "S06",
        "qinghe",
        "dual",
        "常驻的正式员工中午吃饭，一人一天最多走多少？",
        "Q02#meal",
        ("40元",),
    ),
    (
        "S07",
        "qinghe",
        "q_fin",
        "青禾查账抽样一轮得翻几笔单子？那一轮的暗号叫什么？",
        "Q07#audit",
        ("9(?:单|笔)", "竹影七号"),
    ),
    (
        "S08",
        "qinghe",
        "dual",
        "普通活动现场补买些耗用品，同一活动花销能到几多？",
        "Q01#kit",
        ("300元", "场"),
    ),
)


def run(output, model):
    output.mkdir(parents=True, exist_ok=False)
    predeclared = [
        dict(zip(("id", "project", "actor", "question", "expected", "facts"), case))
        for case in CASES
    ]
    cases_data = "".join(encode(case) + "\n" for case in predeclared).encode("utf-8")
    (output / "cases.jsonl").write_bytes(cases_data)
    embedder = BgeEmbedder()
    rows = []
    with (
        closing(sqlite3.connect(":memory:")) as db,
        (output / "trace.jsonl").open("w", encoding="utf-8", buffering=1) as traces,
        (output / "turns.jsonl").open("w", encoding="utf-8", buffering=1) as turns,
    ):
        h = Harness(db, model=model, embedder=embedder)
        execute(db, h, "ingest")
        for case in predeclared:
            actor, project, question = [
                case[key] for key in ("actor", "project", "question")
            ]
            eligible, scope, params = _pool(
                h, actor, h._release("R0"), project, instant(AT)
            )
            for mode, use_vector in (("scoped_bm25", False), ("hybrid", True)):
                probe = Trace(
                    actor, "retrieval_ablation", {"mode": mode, "question": question}
                )
                started = perf_counter()
                ranked = _retrieve(
                    h, probe, embedder, question, eligible, scope, params, use_vector
                )
                spent = round((perf_counter() - started) * 1000, 2)
                refs = [row["ref"] for row in ranked]
                expected = case["expected"]
                trace = execute(
                    db,
                    h,
                    "ask",
                    actor=actor,
                    workspace=project,
                    question=question,
                    as_of=AT,
                    release="R0",
                    mode=mode,
                )
                answer = trace["result"]
                compact = re.sub(r"\s+", "", answer["answer"])
                facts_ok = all(re.search(pattern, compact) for pattern in case["facts"])
                result = dict(
                    id=case["id"],
                    mode=mode,
                    expected=expected,
                    rank=refs.index(expected) + 1 if expected in refs else None,
                    eligible=len(eligible),
                    candidates=refs,
                    retrieval_ms=spent,
                    answer_ms=trace["events"][-1]["elapsed_ms"],
                    passed=answer["status"] == "answer"
                    and expected in answer["citations"]
                    and facts_ok,
                    result=answer,
                    run_id=trace["run_id"],
                )
                trace["ablation_retrieval"] = probe.data["events"]
                rows.append(result)
                traces.write(encode(dict(case_id=case["id"], **trace)) + "\n")
                turns.write(encode(result) + "\n")
                print(case["id"], mode, result["rank"], result["passed"], flush=True)
    stats = {"cases_sha256": sha(cases_data), "embedding": embedder.name}
    for mode in ("scoped_bm25", "hybrid"):
        group = [row for row in rows if row["mode"] == mode]
        stats[mode] = dict(
            total=len(group),
            top1=sum(row["rank"] == 1 for row in group),
            top3=sum(0 < (row["rank"] or 0) <= 3 for row in group),
            full_candidates=sum(row["rank"] is not None for row in group),
            mrr=round(
                sum(1 / row["rank"] if row["rank"] else 0 for row in group)
                / len(group),
                3,
            ),
            answers_passed=sum(row["passed"] for row in group),
            median_retrieval_ms=round(median(row["retrieval_ms"] for row in group), 2),
            median_answer_ms=round(median(row["answer_ms"] for row in group), 1),
        )
    (output / "summary.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    (output / "badcases.jsonl").write_text(
        "".join(
            encode(row) + "\n"
            for row in rows
            if not row["passed"] or row["rank"] is None
        ),
        "utf-8",
    )
    print(json.dumps(stats, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--prompt-key", action="store_true")
    args = parser.parse_args()
    with closing(
        GroundedChatModel.connect(
            getpass("DeepSeek API key: ") if args.prompt_key else None
        )
    ) as model:
        run(args.output, model)
