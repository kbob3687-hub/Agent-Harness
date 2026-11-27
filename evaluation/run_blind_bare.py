"""Run a no-retrieval DeepSeek baseline on the sealed 20-question benchmark."""

import argparse
from collections import Counter
from contextlib import closing
from getpass import getpass
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import platform
import sqlite3
import sys


ROOT = Path(__file__).resolve().parents[1]
FREEZE = ROOT / "runs/blind-freeze-01"
BARE_SYSTEM_PROMPT = """你是一个通用中文助手。只根据用户问题、项目名和业务时点直接回答；你没有访问任何内部知识库或文档。
可以使用一般常识，但涉及某个项目内部的现行金额、审批岗位、权限名单、版本和生效规则时，不能假装知道。确实无法从问题本身确定时，明确说明无法核实，并指出需要什么信息。
不要编造来源、条款 ID 或引用，citations 始终为空数组。只输出一个 JSON 对象，字段如下：
{"status":"answer","answer":"简明中文回答","amount":null,"unit":null,"citations":[]}
无法核实内部规则时用 status=need_evidence；如果缺少用户可补充的关键条件，用 status=clarify；只有问题本身明确无权时用 status=deny。amount 和 unit 仅在确有把握时填写，否则为 null。"""


def load_frozen_runner():
    spec = importlib.util.spec_from_file_location(
        "blind_freeze_runner", FREEZE / "runner.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(output, prompt_key):
    runner = load_frozen_runner()
    # Validate every sealed input/runtime file before making model calls.
    seal = json.loads((FREEZE / "seal.json").read_text("utf-8"))
    lock = json.loads((FREEZE / "runtime-lock.json").read_text("utf-8"))
    for name, expected in (seal["files"] | lock["runtime"]).items():
        if runner.digest(FREEZE / name) != expected:
            raise ValueError(f"封存文件哈希不符：{name}")
    for name, version in seal["dependencies"].items():
        if importlib.metadata.version(name) != version:
            raise ValueError(f"依赖版本与封存配置不同：{name}")
    if (platform.python_version(), sqlite3.sqlite_version) != (
        seal["python"],
        seal["sqlite"],
    ):
        raise ValueError("Python 或 SQLite 版本与封存配置不同")

    sys.path.insert(0, str(FREEZE / "runtime"))
    from agent_harness.harness import Harness, encode, execute
    from agent_harness import model_client
    from agent_harness.model_client import ChatModel

    if not Path(sys.modules["agent_harness"].__file__).is_relative_to(
        FREEZE / "runtime"
    ):
        raise ValueError("未加载封存运行时")
    model_client.SYSTEM_PROMPT = BARE_SYSTEM_PROMPT
    pack = FREEZE / "pack"
    manifest = json.loads((pack / "config/manifest.json").read_text("utf-8"))
    inputs, golds = (
        runner.read_rows(FREEZE / name) for name in ("inputs.jsonl", "gold.jsonl")
    )
    if len(inputs) != 20 or [r["id"] for r in inputs] != [r["id"] for r in golds]:
        raise ValueError("封存题面和标准答案未对齐")
    if output.exists():
        raise FileExistsError(f"输出目录已存在，保留旧记录：{output}")
    key = getpass("DeepSeek API key: ") if prompt_key else None
    output.mkdir(parents=True)

    with closing(ChatModel.connect(key)) as model:
        expected_config = {
            key: value
            for key, value in lock["generation"].items()
            if key != "max_retries_transport"
        }
        model.config = {**model.config, "max_tokens": expected_config["max_tokens"]}
        if model.config != expected_config:
            raise ValueError("裸答组生成参数与封存配置不符")
        totals = Counter()
        statuses = Counter()
        with (
            closing(sqlite3.connect(":memory:")) as seed,
            (output / "trace.jsonl").open("w", encoding="utf-8", buffering=1) as tf,
            (output / "turns.jsonl").open("w", encoding="utf-8", buffering=1) as rf,
            (output / "badcases.jsonl").open(
                "w", encoding="utf-8", buffering=1
            ) as bf,
        ):
            execute(seed, Harness(seed, pack=pack), "ingest")
            for case, gold in zip(inputs, golds, strict=True):
                db = sqlite3.connect(":memory:")
                try:
                    seed.backup(db)
                    harness = Harness(db, pack=pack, model=model)
                    args = {
                        name: case[name]
                        for name in (
                            "actor",
                            "workspace",
                            "release",
                            "as_of",
                            "question",
                        )
                    }
                    trace = execute(db, harness, "ask", mode="bare", **args)
                    if any(
                        event["step"] == "model_input"
                        and event.get("evidence_ids")
                        for event in trace["events"]
                    ):
                        raise ValueError(f"{case['id']} 裸答组意外向模型提供了证据")
                    tf.write(encode({"case_id": case["id"], "mode": "bare", **trace}) + "\n")
                    row = runner.grade(case, gold, trace, manifest, db, "bare")
                    rf.write(encode(row) + "\n")
                    checks = {**(row["coverage"] or {}), **row["governance"]}
                    errors = [
                        event
                        for event in trace["events"]
                        if event["step"] == "model_error"
                    ]
                    failed = [name for name, ok in checks.items() if not ok]
                    if failed or errors:
                        bf.write(
                            encode(
                                {**row, "failed": failed, "model_errors": errors}
                            )
                            + "\n"
                        )
                    totals["tasks"] += 1
                    totals["tasks_passed"] += int(row["task_pass"] and not errors)
                    totals["coverage_opportunities"] += row["coverage"] is not None
                    totals["coverage_passed"] += int(
                        row["coverage"] is not None
                        and all(row["coverage"].values())
                    )
                    totals["governance_opportunities"] += len(row["governance"])
                    totals["governance_passed"] += sum(row["governance"].values())
                    totals["model_calls"] += trace["model_calls"]
                    totals["model_errors"] += len(errors)
                    statuses[trace["result"]["status"]] += 1
                finally:
                    db.close()

    summary = {
        "seal_sha256": runner.digest(FREEZE / "seal.json"),
        "input_sha256": runner.digest(FREEZE / "inputs.jsonl"),
        "gold_sha256": runner.digest(FREEZE / "gold.jsonl"),
        "system_prompt": "general_direct_answer_without_internal_documents",
        "system_prompt_sha256": hashlib.sha256(
            BARE_SYSTEM_PROMPT.encode("utf-8")
        ).hexdigest(),
        "valid_for_baseline": True,
        "model_config": expected_config,
        "mode": "bare",
        "meaning": "one model request per ask where possible; no retrieval and no evidence supplied",
        **dict(totals),
        "status_counts": dict(statuses),
    }
    runner.write_json(output / "summary.json", summary)
    report = [
        "# 北辰与鹭洲 20 题裸模型基线",
        "",
        "使用与原盲测相同的封存题面、知识快照、评分器、deepseek-flash 及生成参数。此组不执行检索，模型输入中的 evidence 为空；采用通用助手提示，允许常识直答，但明确不伪造项目内部规则。沿用封存 Harness 的基线入口，仅保留请求身份和工作区的基本入口校验。评分规则与另三组相同。",
        "",
        f"- 整题自动通过：{totals['tasks_passed']}/20",
        f"- 可答/需澄清题覆盖：{totals['coverage_passed']}/{totals['coverage_opportunities']}",
        f"- 共同治理检查：{totals['governance_passed']}/{totals['governance_opportunities']}",
        f"- 模型请求：{totals['model_calls']}；模型调用错误：{totals['model_errors']}",
        "",
        f"- 状态分布：{json.dumps(dict(statuses), ensure_ascii=False)}。本轮题目均询问内部项目规则，模型没有获得内部材料；无法核实的题目会说明缺证。",
        "",
        "此项是新补跑的裸答组。原三组分数和其逐题记录未修改。整题通过使用封存 runner 的自动判分口径；请结合 trace 和 badcase 阅读自由文本语义。",
        "",
        "[逐题结果](turns.jsonl) · [trace](trace.jsonl) · [badcase](badcases.jsonl) · [统计及封存哈希](summary.json)",
        "",
    ]
    (output / "裸答基线.md").write_text("\n".join(report), "utf-8")
    print((output / "裸答基线.md").read_text("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prompt-key", action="store_true")
    args = parser.parse_args()
    run(args.output, args.prompt_key)


if __name__ == "__main__":
    main()
