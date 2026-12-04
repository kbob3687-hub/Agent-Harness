"""Verify V3 continuation from a fresh knowledge base."""

import argparse
from contextlib import ExitStack, closing
from getpass import getpass
import json
from pathlib import Path
import sqlite3

from agent_harness.harness import Harness, encode, execute
from agent_harness.model_client import ChatModel

BEFORE = "2026-11-24T23:59:59+08:00"
BOUNDARY = "2026-11-25T00:00:00.000000+08:00"


def verify(output, model=None):
    output.mkdir(parents=True, exist_ok=False)
    traces = {}
    mode = "harness" if model else "template"
    with closing(sqlite3.connect(output / "snapshot.sqlite3")) as db:
        harness = Harness(db, model=model)

        def operation(name, command, **args):
            trace = execute(db, harness, command, **args)
            traces[name] = trace
            return trace["result"]

        def ask(name, question, previous=None, **args):
            return operation(
                name,
                "ask",
                question=question,
                mode=mode,
                continue_from=traces[previous]["run_id"] if previous else None,
                **{"actor": "dual", "workspace": "qinghe", "as_of": BEFORE, **args},
            )

        operation("接入", "ingest")
        start = ask("原问题", "青禾活动的普通场次现场物料上限是多少？")
        no_release = ask("R0尚无生效点", "那生效之后呢？", "原问题", release="R0")
        ticket = operation(
            "反馈",
            "feedback",
            actor="dual",
            run_id=traces["原问题"]["run_id"],
            proposal="核实普通场次物料签发单",
        )
        operation(
            "发布", "publish", actor="q_owner", ticket_id=ticket["ticket"], release="R1"
        )
        before = ask("生效前", "11 月 24 日 23:59:59 的普通场次上限呢？", "原问题")
        after = ask("生效后", "那生效之后呢？", "生效前")
        switched = ask("切换项目", "换到云帆呢？", "生效后")
        same_time = ask("同一时间", "那同一时刻的上限呢？", "切换项目")
        historical = ask("历史查询", "再查青禾11月22日当时的普通场次标准。", "同一时间")
        dated = ask("含事项的日期追问", "那11月25日零点青禾的物料上限呢？", "历史查询")
        relative = ask("相对日期", "那明天呢？", "历史查询")
        ambiguous = ask("多个日期", "11月24日、11月25日呢？", "生效后")
        unrelated = ask("其他业务", "场地押金找谁批？", "生效后")
        old_release = ask("旧快照", "11月25日零点呢？", "原问题", release="R0")
        foreign = ask(
            "他人运行编号", "云帆。", "原问题", actor="y_reader", workspace="yunfan"
        )
        ask("单项目用户首轮", "青禾普通场次现场物料上限？", actor="q_reader")
        denied = ask(
            "切换到无权项目", "换到云帆呢？", "单项目用户首轮", actor="q_reader"
        )

    def cited(result, amount, ref):
        return (result.get("amount"), result["citations"]) == (amount, [ref])

    checks = {
        "原问题": cited(start, 300, "Q01#kit"),
        "未发布知识快照不推断新规": no_release["status"] == "clarify"
        and not no_release["citations"],
        "生效前一秒": cited(before, 300, "Q01#kit"),
        "生效后从当前快照解析时点": cited(after, 500, "Q06#kit")
        and after["as_of"] == BOUNDARY
        and after["release"] == "R1",
        "切换项目同额不同据": cited(switched, 500, "Y01#kit")
        and switched["space"] == "yunfan"
        and switched["as_of"] == BOUNDARY,
        "继承切换后的项目和时点": cited(same_time, 500, "Y01#kit")
        and same_time["as_of"] == BOUNDARY,
        "新快照可按历史业务时间取证": cited(historical, 300, "Q01#kit")
        and historical["as_of"].startswith("2026-11-22"),
        "重提事项仍按新日期查": cited(dated, 500, "Q06#kit")
        and dated["as_of"] == BOUNDARY,
        "明天按请求时间解析": cited(relative, 500, "Q06#kit")
        and relative["as_of"].startswith("2026-11-25"),
        "多个日期触发澄清": ambiguous["status"] == "clarify"
        and "日期" in ambiguous["answer"],
        "新业务重新检索场地押金依据": unrelated["status"] == "answer"
        and unrelated["citations"] == ["Q01#venue"] and "运营主管" in unrelated["answer"],
        "显式旧快照使用旧资料": cited(old_release, 300, "Q01#kit")
        and old_release["release"] == "R0",
        "他人运行编号不可续答": foreign["status"] == "clarify"
        and not foreign["citations"],
        "跨项目重验权限": denied["status"] == "deny"
        and not denied["citations"]
        and not any(
            e["step"] in ("retrieve", "model_input")
            for e in traces["切换到无权项目"]["events"]
        ),
    }
    if model:
        inputs = [e for e in traces["切换项目"]["events"] if e["step"] == "model_input"]
        checks["模型只收到目标项目新证据与解析时点"] = bool(inputs) and all(
            event["evidence_ids"] == ["Y01#kit"]
            and json.loads(event["messages"][-1]["content"])["as_of"] == BOUNDARY
            and "history" not in json.loads(event["messages"][-1]["content"])
            for event in inputs
        )
    report = {
        "mode": mode,
        "checks": checks,
        "turns": {
            name: {"run_id": t["run_id"], **t["result"]} for name, t in traces.items()
        },
    }
    (output / "result.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    (output / "trace.jsonl").write_text(
        "".join(encode(dict(scenario=name, **t)) + "\n" for name, t in traces.items()),
        "utf-8",
    )
    print(f"{sum(checks.values())}/{len(checks)} continuation checks passed")
    for name, ok in checks.items():
        if not ok:
            print(name)
    return all(checks.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--prompt-key", action="store_true", help="使用 DeepSeek 复验，终端不回显密钥"
    )
    args = parser.parse_args()
    with ExitStack() as stack:
        model = (
            stack.enter_context(
                closing(ChatModel.connect(getpass("DeepSeek API key: ")))
            )
            if args.prompt_key
            else None
        )
        raise SystemExit(0 if verify(args.output, model) else 1)
