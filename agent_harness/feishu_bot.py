"""Feishu group questions routed through the existing project harness."""

from datetime import datetime
import json
import logging
import os
import re
from time import time

from .harness import Harness, TZ, execute

MESSAGE_EVENT = "im.message.receive_v1"


def enqueue_message(db, payload):
    event = payload["event"]
    sender = event.get("sender", {})
    message = event.get("message", {})
    chat_id = message.get("chat_id")
    if (sender.get("sender_type") == "user" and message.get("chat_type") == "group"
            and chat_id and not os.environ.get("FEISHU_GROUP_ID")):
        logging.warning("收到飞书群消息，请设置 FEISHU_GROUP_ID=%s 后重启接收服务", chat_id)
    if (sender.get("sender_type") != "user" or message.get("chat_type") != "group"
            or message.get("message_type") != "text"
            or chat_id != os.environ.get("FEISHU_GROUP_ID")):
        return False
    message_id = message.get("message_id")
    if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]+", message_id):
        return False
    content = json.loads(message.get("content", "{}"))
    question = content.get("text", "")
    if not isinstance(question, str):
        return False
    for mention in message.get("mentions", []):
        key = mention.get("key")
        if isinstance(key, str):
            question = question.replace(key, "")
    question = question.strip()
    if not question:
        return False
    with db:
        return db.execute(
            """INSERT INTO feishu_bot_messages(message_id,chat_id,question,ready_at)
               VALUES(?,?,?,?) ON CONFLICT(message_id) DO NOTHING""",
            (message_id, chat_id, question[:2000], time()),
        ).rowcount == 1


def process_message(db, client):
    row = db.execute(
        """SELECT * FROM feishu_bot_messages WHERE status='pending' AND ready_at<=?
           ORDER BY ready_at LIMIT 1""", (time(),)
    ).fetchone()
    if row is None:
        return False
    try:
        harness = Harness(db)
        trace = execute(
            db, harness, "ask", actor="q_reader", workspace="qinghe",
            question=row["question"], as_of=datetime.now(TZ).isoformat(),
            mode="template",
        )
        result = trace["result"]
        card = {
            "config": {"wide_screen_mode": True},
            "header": {"template": "blue", "title": {"tag": "plain_text", "content": "青禾规则助手"}},
            "elements": [
                {"tag": "div", "text": {"tag": "plain_text", "content": result["answer"]}},
                {"tag": "note", "elements": [{"tag": "plain_text",
                 "content": "依据：" + ("、".join(result.get("citations", [])) or "暂无可用依据")}]},
            ],
        }
        client.reply_card(row["message_id"], card)
        with db:
            db.execute("UPDATE feishu_bot_messages SET status='sent',last_error=NULL WHERE message_id=?",
                       (row["message_id"],))
    except Exception as exc:
        with db:
            db.execute(
                """UPDATE feishu_bot_messages SET attempts=attempts+1,ready_at=?,last_error=?
                   WHERE message_id=? AND status='pending'""",
                (time() + min(300, 2 ** min(row["attempts"] + 1, 9)),
                 str(exc)[:500], row["message_id"]),
            )
    return True


def due_in(db):
    row = db.execute(
        "SELECT min(ready_at) FROM feishu_bot_messages WHERE status='pending'"
    ).fetchone()
    return max(0, row[0] - time()) if row[0] is not None else None
