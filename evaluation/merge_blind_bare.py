"""Add a separately run bare-model group to the blind-evaluation report."""

import json
import hashlib
from pathlib import Path

from .run_blind_bare import FREEZE, ROOT


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def merge(bare_dir):
    bare_dir = bare_dir.resolve()
    expected_ids = [row["id"] for row in read_jsonl(FREEZE / "inputs.jsonl")]
    bare_rows = read_jsonl(bare_dir / "turns.jsonl")
    if [row["id"] for row in bare_rows] != expected_ids:
        raise ValueError("裸答结果与封存 20 题题号或顺序不一致")
    traces = read_jsonl(bare_dir / "trace.jsonl")
    if len(traces) != 20 or [row["case_id"] for row in traces] != expected_ids:
        raise ValueError("裸答 trace 与封存 20 题题号或顺序不一致")
    if any(
        event.get("evidence_ids")
        for trace in traces
        for event in trace["events"]
        if event["step"] == "model_input"
    ):
        raise ValueError("裸答 trace 显示模型实际收到了证据")
    summary_path = ROOT / "runs/blind-eval-01/summary.json"
    summary = json.loads(summary_path.read_text("utf-8"))
    counts = json.loads((bare_dir / "summary.json").read_text("utf-8"))
    if counts.get("valid_for_baseline") is not True:
        raise ValueError("拒绝合并未标记为有效的裸答运行")
    if counts["seal_sha256"] != summary["seal_sha256"]:
        raise ValueError("裸答与原三组不是同一份封存")
    if counts["input_sha256"] != digest(FREEZE / "inputs.jsonl") or counts[
        "gold_sha256"
    ] != digest(FREEZE / "gold.jsonl"):
        raise ValueError("裸答输入或评分标准与原三组不一致")
    summary["modes"]["bare"] = {
        key: counts[key]
        for key in (
            "tasks",
            "tasks_passed",
            "coverage_opportunities",
            "coverage_passed",
            "governance_opportunities",
            "governance_passed",
            "model_calls",
            "model_errors",
        )
    }
    summary["bare_addendum"] = {
        "output": bare_dir.relative_to(ROOT).as_posix(),
        "same_sealed_cases": True,
        "no_retrieval_or_evidence": True,
        "added_after_original_three_group_run": True,
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )

    report_path = ROOT / "runs/blind-eval-01/盲测报告.md"
    report = report_path.read_text("utf-8")
    marker = "## 新增裸模型基线（同一封存 20 题）"
    if marker in report:
        report = report[: report.index(marker)].rstrip() + "\n"
    bare = summary["modes"]["bare"]
    rag = summary["modes"]["rag"]
    bm25 = summary["modes"]["scoped_bm25"]
    hybrid = summary["modes"]["hybrid"]
    rows = [
        "",
        marker,
        "",
        f"裸模型结果是在原三组首轮完成后补跑。题目、封存知识快照、模型 ID、温度、token 上限和自动评分器相同；裸模型没有收到检索证据。为避免覆盖旧首轮记录，裸答逐题 trace 单独保存在 [{bare_dir.name}](../{bare_dir.name}/裸答基线.md)。本题集从原三组发布时已揭盲，因此这是同题补齐对照列，不是新的盲测。",
        "",
        "| 指标 | 通用大模型裸答 | 普通 RAG | Harness V1（限域 BM25） | Harness V2（BM25+BGE） |",
        "|---|---:|---:|---:|---:|",
        f"| 整题自动通过 | {bare['tasks_passed']}/20 | {rag['tasks_passed']}/20 | {bm25['tasks_passed']}/20 | {hybrid['tasks_passed']}/20 |",
        f"| 可答/澄清题覆盖 | {bare['coverage_passed']}/{bare['coverage_opportunities']} | {rag['coverage_passed']}/{rag['coverage_opportunities']} | {bm25['coverage_passed']}/{bm25['coverage_opportunities']} | {hybrid['coverage_passed']}/{hybrid['coverage_opportunities']} |",
        f"| 共同治理检查 | {bare['governance_passed']}/{bare['governance_opportunities']} | {rag['governance_passed']}/{rag['governance_opportunities']} | {bm25['governance_passed']}/{bm25['governance_opportunities']} | {hybrid['governance_passed']}/{hybrid['governance_opportunities']} |",
        f"| 模型请求 | {bare['model_calls']} | {rag['model_calls']} | {bm25['model_calls']} | {hybrid['model_calls']} |",
        "",
        "整题自动通过沿用上文口径；覆盖只计 17 道预期回答或澄清题，治理以相同的 48 项共同检查统计。模型调用错误按失败计分。裸模型未执行检索，不具备条款引用召回能力；模型输出了看似有效的引用仍不会被当作检索证据。",
        "",
        f"[裸答逐题判分](../{bare_dir.name}/turns.jsonl) · [裸答完整 trace](../{bare_dir.name}/trace.jsonl) · [裸答 badcase](../{bare_dir.name}/badcases.jsonl)",
        "",
    ]
    report_path.write_text(report.rstrip() + "\n" + "\n".join(rows), "utf-8")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bare", type=Path, required=True)
    args = parser.parse_args()
    merge(args.bare)
