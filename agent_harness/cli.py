"""Command-line entry points for reimbursement QA, feedback and publication."""

import argparse
from contextlib import closing
from getpass import getpass
import json
from pathlib import Path
import sqlite3

from .harness import PACK, ROOT, Harness, encode, execute
from .embeddings import BgeEmbedder
from .grounded_model import GroundedChatModel
from .model_client import ChatModel
from .raw_ingest import ExtractionModel, stage_sources
from .tool_agent import ToolCallingChatModel


def main():
    cli = argparse.ArgumentParser(prog="python -m agent_harness", description=__doc__)
    cli.add_argument("--db", type=Path, default=ROOT / "local.sqlite3")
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
    review_approve.add_argument("--replaces")
    review_approve.add_argument("--amount", type=int)
    review_approve.add_argument("--unit")
    review_publish = sub.add_parser("review-publish", help="Owner 发布指定审核版本")
    review_publish.add_argument("--actor", required=True)
    review_publish.add_argument("--candidate", required=True, type=int)
    review_publish.add_argument("--revision", required=True, type=int)
    ask = sub.add_parser("ask")
    ask.add_argument("--actor", required=True)
    ask.add_argument("--workspace")
    ask.add_argument("--as-of", required=True, help="带时区的业务时点")
    ask.add_argument("--release", help="默认最新已发布快照")
    ask.add_argument("--continue-from", help="上一轮同用户问答的运行编号")
    ask.add_argument(
        "--mode", choices=("auto", "template", "bare", "rag", "harness", "hybrid", "scoped_bm25", "tool_agent"), default="auto",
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
        manifest = json.loads((PACK / "config/manifest.json").read_text("utf-8"))
        projects = {key: value["name"] for key, value in manifest["spaces"].items()}
        key = getpass("DeepSeek API key: ") if args.pop("prompt_key") else None
        with closing(ExtractionModel.connect(key)) as model:
            print(encode(stage_sources(projects=projects, model=model, **args)))
        return
    with closing(sqlite3.connect(database, timeout=10)) as db:
        h = Harness(db)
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
        if command == "ask" and args["mode"] != "template":
            hybrid_mode = args["mode"] in ("harness", "hybrid")
            if args["mode"] in ("auto", "tool_agent"):
                adapter = ToolCallingChatModel
            elif hybrid_mode or args["mode"] == "scoped_bm25":
                adapter = GroundedChatModel
            else:
                adapter = ChatModel
            with closing(adapter.connect()) as model:
                h.model = model
                if hybrid_mode:
                    args["mode"] = "hybrid"
                if hybrid_mode or args["mode"] == "auto":
                    h.embedder = BgeEmbedder()
                trace = execute(db, h, command, **args)
        else:
            trace = execute(db, h, command.replace("-", "_"), **args)
        print(encode({"run_id": trace["run_id"], **trace["result"]}))
