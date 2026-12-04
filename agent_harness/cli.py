"""Command-line entry points for reimbursement QA, feedback and publication."""

import argparse
from contextlib import closing
from getpass import getpass
import json
import os
from pathlib import Path
import sqlite3

from .harness import ROOT, Harness, encode, execute
from .feishu import FeishuClient, bind, change_for_review, classify_baseline, is_history_question, stage_review
from .embeddings import BgeEmbedder
from .grounded_model import GroundedChatModel
from .model_client import ChatModel
from .raw_ingest import ExtractionModel, stage_sources
from .tool_agent import ToolCallingChatModel


def main():
    cli = argparse.ArgumentParser(prog="python -m agent_harness", description=__doc__)
    cli.add_argument("--db", type=Path, default=Path(os.environ.get("AGENT_HARNESS_DB", ROOT / "local.sqlite3")))
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest")
    raw = sub.add_parser("ingest-raw", help="从无标签 UTF-8 文档提取待复核候选")
    raw.add_argument("paths", nargs="+", type=Path)
    raw.add_argument("--output", required=True, type=Path)
    raw.add_argument("--prompt-key", action="store_true")
    review_import = sub.add_parser("review-import", help="校验原文并导入候选")
    review_import.add_argument("--actor", required=True)
    review_import.add_argument("--workspace", required=True)
    review_import.add_argument("--source", required=True, type=Path)
    review_import.add_argument("--artifact", required=True, type=Path)
    review_list = sub.add_parser("review-list", help="查看授权项目内的候选")
    review_list.add_argument("--actor", required=True)
    review_list.add_argument("--workspace")
    review_approve = sub.add_parser("review-approve", help="Owner 核准候选和正式字段")
    review_approve.add_argument("--actor", required=True)
    review_approve.add_argument("--candidate", required=True, type=int)
    review_approve.add_argument("--family", required=True)
    review_approve.add_argument("--effective-from", required=True)
    review_approve.add_argument("--rule-text")
    review_approve.add_argument("--project")
    review_approve.add_argument("--replaces", help="替代或撤回的指定条款")
    review_approve.add_argument("--operation", choices=("parallel", "replace", "withdraw"))
    review_approve.add_argument("--conditions", type=json.loads, help="规范适用条件的 JSON 对象")
    review_approve.add_argument("--source-type", choices=("sop", "policy", "minutes", "chat", "case"), default="sop")
    review_approve.add_argument("--amount", type=int)
    review_approve.add_argument("--rule-value", help="核准正文中同一事项的可比较取值")
    review_approve.add_argument("--unit")
    review_publish = sub.add_parser("review-publish", help="Owner 发布指定审核版本")
    review_publish.add_argument("--actor", required=True)
    review_publish.add_argument("--candidate", required=True, type=int)
    review_publish.add_argument("--revision", required=True, type=int)
    feishu_bind = sub.add_parser("feishu-bind", help="绑定授权的飞书文档并保存基线")
    feishu_bind.add_argument("--actor", required=True)
    feishu_bind.add_argument("--workspace", required=True)
    feishu_bind.add_argument("--url", required=True)
    classify = sub.add_parser("feishu-classify", help="以 Owner 身份标注已核验的飞书快照版本")
    classify.add_argument("--actor", required=True)
    classify.add_argument("--document", required=True, help="飞书文档 ID 或链接")
    classify.add_argument("--revision", required=True, type=int)
    classify.add_argument("--source-type", required=True, choices=("sop", "policy", "minutes", "archived"))
    classify.add_argument("--effective-from", required=True, help="带时区的生效时点")
    feishu_serve = sub.add_parser("feishu-serve", help="接收飞书回调并计算段落变更")
    feishu_serve.add_argument("--host", default="127.0.0.1")
    feishu_serve.add_argument("--port", type=int, default=8765)
    sub.add_parser("feishu-listen", help="通过飞书长连接接收事件并计算段落变更")
    feishu_history = sub.add_parser("feishu-history", help="按项目、文档及时间范围查变更")
    feishu_history.add_argument("--actor", required=True)
    feishu_history.add_argument("--workspace", required=True)
    feishu_history.add_argument("--document", help="飞书文档 ID 或链接")
    feishu_history.add_argument("--from", dest="start", required=True)
    feishu_history.add_argument("--to", dest="end", required=True)
    feishu_stage = sub.add_parser("feishu-stage", help="将变动段落送入现有审核流程")
    feishu_stage.add_argument("--actor", required=True)
    feishu_stage.add_argument("--change", required=True, type=int)
    feishu_stage.add_argument("--extract", action="store_true", help="用模型从该段落抽取候选")
    feishu_stage.add_argument("--prompt-key", action="store_true")
    ask = sub.add_parser("ask")
    ask.add_argument("--actor", required=True)
    ask.add_argument("--workspace")
    ask.add_argument("--as-of", required=True, help="带时区的业务时点")
    ask.add_argument("--release", help="默认最新已发布快照")
    ask.add_argument("--continue-from", help="上一轮同用户问答的运行编号")
    ask.add_argument(
        "--mode", choices=("auto", "template", "subsidy_demo", "bare", "rag", "flat_rag", "scoped_rag", "harness", "hybrid", "scoped_bm25", "tool_agent"), default="auto",
        help="auto 先混搜再按需调用工具，template 提供离线演示",
    )
    ask.add_argument("question")
    feed = sub.add_parser("feedback")
    feed.add_argument("--actor", required=True)
    feed.add_argument("--run-id", required=True)
    feed.add_argument("proposal")
    pub = sub.add_parser("publish")
    pub.add_argument("--actor", required=True)
    pub.add_argument("--ticket-id", required=True, type=int)
    pub.add_argument("--release", required=True)
    dump = sub.add_parser("trace", help="本机管理员导出审计记录")
    dump.add_argument("--run-id")
    args = vars(cli.parse_args())
    database = args.pop("db")
    command = args.pop("command")
    if command == "ingest-raw":
        with closing(sqlite3.connect(":memory:")) as config_db:
            manifest = Harness(config_db).m
        projects = {key: value["name"] for key, value in manifest["spaces"].items()}
        key = getpass("DeepSeek API key: ") if args.pop("prompt_key") else None
        with closing(ExtractionModel.connect(key)) as model:
            print(encode(stage_sources(projects=projects, model=model, **args)))
        return
    if command in ("feishu-bind", "feishu-serve", "feishu-listen"):
        client = FeishuClient(os.environ.get("FEISHU_APP_ID"), os.environ.get("FEISHU_APP_SECRET"),
                              os.environ.get("FEISHU_USER_ACCESS_TOKEN"))
    with closing(sqlite3.connect(database, timeout=10)) as db:
        h = Harness(db)
        if command == "feishu-listen":
            from .feishu_webhook import listen

            try:
                print("正在连接飞书长连接服务…", flush=True)
                listen(database, client)
            except ValueError as exc:
                cli.error(str(exc))
            return
        if command == "feishu-classify":
            try:
                print(encode(classify_baseline(h, **args)))
            except ValueError as exc:
                cli.error(str(exc))
            return
        if command == "feishu-bind":
            print(encode(bind(h, client=client, **args)))
            return
        if command == "feishu-serve":
            from .feishu_webhook import serve

            serve((args["host"], args["port"]), database, client,
                  os.environ.get("FEISHU_VERIFICATION_TOKEN"), os.environ.get("FEISHU_ENCRYPT_KEY"),
                  os.environ.get("FEISHU_APP_ID"))
            return
        if command == "feishu-stage":
            row = change_for_review(h, args["actor"], args["change"])
            if row is None:
                print(encode({"status": "deny"}))
                return
            if args["extract"]:
                key = getpass("DeepSeek API key: ") if args["prompt_key"] else None
                with closing(ExtractionModel.connect(key)) as model:
                    trace = stage_review(h, args["actor"], row, model)
            else:
                trace = stage_review(h, args["actor"], row)
            print(encode({"run_id": trace["run_id"], **trace["result"]}))
            return
        if command == "trace":
            run_id = args["run_id"]
            rows = (
                db.execute("SELECT data FROM runs WHERE id=?", (run_id,))
                if run_id
                else db.execute("SELECT data FROM runs ORDER BY rowid")
            )
            for row in rows:
                print(row["data"])
            return
        offline_history = (
            command == "ask"
            and args["mode"] not in ("bare", "rag", "flat_rag", "scoped_rag")
            and is_history_question(args["question"])
        )
        if command == "ask" and args["mode"] not in ("template", "subsidy_demo") and not offline_history:
            hybrid_mode = args["mode"] in ("harness", "hybrid")
            if args["mode"] in ("auto", "tool_agent"):
                adapter = ToolCallingChatModel
            elif hybrid_mode or args["mode"] == "scoped_bm25":
                adapter = GroundedChatModel
            else:
                adapter = ChatModel
            with closing(adapter.connect()) as model:
                h.model = model
                if hybrid_mode or args["mode"] == "auto":
                    h.embedder = BgeEmbedder()
                elif args["mode"] in ("flat_rag", "scoped_rag"):
                    try:
                        h.embedder = BgeEmbedder()
                    except ValueError:
                        h.embedder = None
                trace = execute(db, h, command, **args)
        else:
            trace = execute(db, h, command.replace("-", "_"), **args)
        print(encode({"run_id": trace["run_id"], **trace["result"]}))
