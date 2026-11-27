"""Check raw extraction, review, publication and provenance on public source text."""

import argparse
from contextlib import closing
from getpass import getpass
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3

from agent_harness.embeddings import BgeEmbedder
from agent_harness.harness import Harness, PACK, encode, execute
from agent_harness.raw_ingest import ExtractionModel, stage_sources
from agent_harness.tool_agent import ToolCallingChatModel


CASES = (
    dict(
        file="kubernetes.md",
        project="platform",
        name="Kubernetes",
        family="probes",
        url="https://kubernetes.io/zh-cn/docs/concepts/workloads/pods/probes/",
        download_url="https://raw.githubusercontent.com/kubernetes/website/main/content/zh-cn/docs/concepts/workloads/pods/probes.md",
        capture="上游完整 Markdown，包含英文注释和代码",
        quote_pattern=r"启动探针成功之前不执行存活探针或就绪探针",
        question="Kubernetes 的应用还没启动完，启动探针还没过，这会跑另外两种健康检查吗？",
        expected=r"(不执行|不会|才会|之后才).*(存活探针|就绪探针)",
    ),
    dict(
        file="museum.txt",
        project="museum",
        name="中国国家博物馆",
        family="opening",
        url="https://www.beijing.gov.cn/fuwu/bmfw/sy/jrts/202609/t20260923_4877497.html",
        capture="官方网页正文可读节选，保留原文字句，位置相对本地节选",
        quote_pattern=r"10月1日至7日.{0,15}正常开放.*9月30日.*暂停开放",
        question="按这份历史公告，2026 年国庆的 10 月 1 日至 7 日开不开，9 月 30 日又开不开？",
        expected=r"(正常开放|开馆).*?(暂停开放|闭馆|不开)",
    ),
)


def run(output, source_dir, key):
    manifest = json.loads((PACK / "config/manifest.json").read_text("utf-8"))
    for case in CASES:
        project = case["project"]
        manifest["spaces"][project] = {"name": case["name"], "owner": "public_reviewer"}
    manifest["actors"]["public_reviewer"] = {
        "member": [c["project"] for c in CASES],
        "owner": [c["project"] for c in CASES],
    }
    manifest["actors"]["public_reader"] = {
        "member": [c["project"] for c in CASES],
        "owner": [],
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "protocol.json").write_text(
        json.dumps(CASES, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    pack = output / "local-pack"
    shutil.copytree(PACK, pack)
    (pack / "config/manifest.json").write_text(encode(manifest), "utf-8")
    projects = {case["project"]: case["name"] for case in CASES}
    with closing(ExtractionModel.connect(key)) as extractor:
        staged = stage_sources(
            [source_dir / c["file"] for c in CASES],
            output / "staged",
            projects,
            extractor,
        )
    outcomes = []
    with (
        closing(sqlite3.connect(output / "public.sqlite3")) as db,
        closing(ToolCallingChatModel.connect(key)) as model,
        (output / "trace.jsonl").open("w", encoding="utf-8", buffering=1) as traces,
    ):
        harness = Harness(db, pack=pack, model=model, embedder=BgeEmbedder())

        def call(command, **params):
            trace = execute(db, harness, command, **params)
            traces.write(encode(trace) + "\n")
            return trace["result"]

        call("ingest")
        for case, item in zip(CASES, staged, strict=True):
            source = source_dir / case["file"]
            artifact = output / "staged" / item["artifact"]
            extraction = json.loads(artifact.read_text("utf-8"))
            raw = source.read_bytes()
            outcome = dict(
                file=case["file"],
                url=case["url"],
                capture=case["capture"],
                characters=extraction["characters"],
                sha256=hashlib.sha256(raw).hexdigest(),
                windows=len(extraction["windows"]),
                claims=len(extraction["claims"]),
                extraction_status=extraction["extraction_status"],
                approved=False,
                passed=False,
            )
            target = next(
                (
                    row
                    for row in extraction["claims"]
                    if re.search(
                        case["quote_pattern"], re.sub(r"\s+", "", row["quote"])
                    )
                ),
                None,
            )
            if target is None:
                outcomes.append({**outcome, "reason": "未抽取到预定原文证据"})
                continue
            imported = call(
                "review_import",
                actor="public_reader",
                workspace=case["project"],
                source=source,
                artifact=artifact,
            )
            pos = extraction["claims"].index(target)
            candidate = imported["candidates"][pos]
            approved = call(
                "review_approve",
                actor="public_reviewer",
                candidate=candidate,
                family=case["family"],
                effective_from="2026-11-27T00:00:00+08:00",
                rule_text=target["quote"],
            )
            published = call(
                "review_publish",
                actor="public_reviewer",
                candidate=candidate,
                revision=approved["revision"],
            )
            result = call(
                "ask",
                actor="public_reader",
                workspace=case["project"],
                question=case["question"],
                as_of="2026-11-27T12:00:00+08:00",
                mode="auto",
            )
            citation = next(
                (s for s in result.get("sources", []) if s["ref"] == published["ref"]),
                None,
            )
            verified = bool(
                citation
                and citation["sha256"] == outcome["sha256"]
                and raw.decode("utf-8-sig")[citation["start"] : citation["end"]]
                == target["quote"]
            )
            outcome.update(
                approved=True,
                extracted_target=True,
                reference=published["ref"],
                original_offsets=[target["start"], target["end"]],
                verified_offsets=verified,
                passed=verified
                and result["status"] == "answer"
                and bool(
                    re.search(case["expected"], re.sub(r"\s+", "", result["answer"]))
                ),
            )
            outcomes.append(outcome)
            print(case["project"], outcome["passed"], flush=True)
    (output / "summary.json").write_text(
        json.dumps(outcomes, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    print(json.dumps(outcomes, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--source-dir", required=True, type=Path)
    cli.add_argument("--prompt-key", action="store_true")
    args = cli.parse_args()
    run(
        args.output,
        args.source_dir,
        getpass("DeepSeek API key: ") if args.prompt_key else None,
    )
