"""Command-line entry points for reimbursement QA, feedback and publication."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from .harness import ROOT, Harness, encode, execute
from .embeddings import BgeEmbedder
from .grounded_model import GroundedChatModel
from .model_client import ChatModel
from .tool_agent import ToolCallingChatModel


def main():
    cli = argparse.ArgumentParser(prog="python -m agent_harness", description=__doc__)
    cli.add_argument("--db", type=Path, default=ROOT / "local.sqlite3")
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest")
    ask = sub.add_parser("ask")
    ask.add_argument("--actor", required=True)
    ask.add_argument("--workspace")
    ask.add_argument("--as-of", required=True, help="带时区的业务时点")
    ask.add_argument("--release", help="默认最新已发布快照")
    ask.add_argument("--continue-from", help="上一轮同用户问答的运行编号")
    ask.add_argument(
        "--mode", choices=("template", "bare", "rag", "harness", "hybrid", "scoped_bm25", "tool_agent"), default="template",
        help="harness / hybrid 使用限域混合检索；template 为本地演示",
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
            if args["mode"] == "tool_agent":
                adapter = ToolCallingChatModel
            elif hybrid_mode or args["mode"] == "scoped_bm25":
                adapter = GroundedChatModel
            else:
                adapter = ChatModel
            with closing(adapter.connect()) as model:
                h.model = model
                if hybrid_mode:
                    args["mode"] = "hybrid"
                    h.embedder = BgeEmbedder()
                trace = execute(db, h, command, **args)
        else:
            trace = execute(db, h, command, **args)
        print(encode({"run_id": trace["run_id"], **trace["result"]}))
