"""Feishu group questions routed through the existing project harness."""

from datetime import datetime
from hmac import compare_digest
import json
import logging
import os
import re
from time import time
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .feishu import document_id, is_history_question
from .feishu_rules import group_sources, pending_rules
from .harness import TZ, encode, instant

MESSAGE_EVENT = "im.message.receive_v1"
WORKSPACE = "qinghe"
READER = "q_reader"
UNAVAILABLE = "当前没有可在本群确认的规则。请联系青禾项目负责人。"
INTERNAL_REF = re.compile(r"\b[A-Z]+\d+#[a-z]+\b")


def enqueue_message(db, payload):
    event = payload["event"]
    sender = event.get("sender", {})
    message = event.get("message", {})
    chat_id = message.get("chat_id")
    group_id = os.environ.get("FEISHU_GROUP_ID")
    bot_id = os.environ.get("FEISHU_BOT_OPEN_ID")
    if sender.get("sender_type") == "user" and message.get("chat_type") == "group" and not group_id:
        logging.warning("收到飞书群消息，请设置 FEISHU_GROUP_ID=%s 后重启接收服务", chat_id)
    if (sender.get("sender_type") != "user" or message.get("chat_type") != "group"
            or message.get("message_type") != "text"
            or not group_id or chat_id != group_id or not bot_id):
        return False
    message_id = message.get("message_id")
    if not isinstance(message_id, str) or not re.fullmatch(r"om_[A-Za-z0-9_-]+", message_id):
        return False
    content = json.loads(message.get("content", "{}"))
    question = content.get("text", "")
    if not isinstance(question, str):
        return False
    keys = [(item.get("key"), (item.get("id") or {}).get("open_id"))
            for item in message.get("mentions") or []]
    if not any(key and key in question and open_id == bot_id for key, open_id in keys):
        return False
    for key, _ in sorted(keys, key=lambda item: len(item[0] or ""), reverse=True):
        if key:
            question = question.replace(key, "")
    question = question.strip()
    if not question:
        return False
    with db:
        return db.execute(
            """INSERT INTO feishu_bot_messages(message_id,chat_id,question,ready_at,status)
               VALUES(?,?,?,?,'verified') ON CONFLICT(message_id) DO NOTHING""",
            (message_id, chat_id, question[:2000], time()),
        ).rowcount == 1


def authorized_group(group, token):
    expected = os.environ.get("FEISHU_GROUP_API_TOKEN")
    return bool(group and group == os.environ.get("FEISHU_GROUP_ID") and token and expected
                and compare_digest(token.encode(), expected.encode()))


def group_answer(h, question):
    """Project the existing template answer onto explicitly shared material."""
    as_of = instant(datetime.now(TZ).isoformat())
    unavailable = {"answer": UNAVAILABLE, "as_of": as_of, "citations": [], "pending": []}
    shared = {value.strip() for value in os.environ.get("FEISHU_GROUP_SHARED_DOCS", "").split(",")}
    shared_documents = {value[5:] for value in shared if value.startswith("docx:")}
    if not question.strip() or shared <= {""} or is_history_question(question):
        return unavailable
    db = h.db
    db.execute("BEGIN IMMEDIATE")
    try:
        # Use all project evidence to resolve the current rule, then verify its
        # shareability. An unshared replacement must not revive an older rule.
        result = h.ask(READER, WORKSPACE, question, as_of, mode="template")["result"]
        refs = list(dict.fromkeys(ref for key in ("citations", "advisory_citations", "decisive_citations")
                                  for ref in (result.get(key) or [])))
        status = result.get("status")
        if result.get("space") != WORKSPACE or status not in ("answer", "clarify", "need_evidence"):
            return unavailable
        drafts = pending_rules(db, WORKSPACE, result.get("family"), question, shared_documents)
        if status != "answer":
            return (dict(unavailable, answer="没有查到已生效的对应规则。",
                         pending=drafts, change_id=drafts[0]["change_id"]) if drafts else unavailable)
        if not refs:
            return unavailable
        citations, change_ids = [], []
        sources = group_sources(h, refs, WORKSPACE)
        titles = {}
        for ref in refs:
            row = db.execute(
                """SELECT d.id,d.space,d.visibility,c.body,coalesce(w.starts,c.starts,d.recorded_on) AS starts,w.ends
                   FROM chunks c JOIN docs d ON d.id=c.doc LEFT JOIN rule_windows w ON w.ref=c.ref
                   WHERE c.ref=?""", (ref,),
            ).fetchone()
            if not row or row["space"] not in (WORKSPACE, "team") or row["visibility"] != "space_member":
                return unavailable
            origins = db.execute(
                """SELECT d.id,d.title,d.url,c.id AS change_id FROM raw_candidates r
                   JOIN feishu_review_sources s ON s.candidate=r.id
                   JOIN feishu_changes c ON c.id=s.change_id JOIN feishu_batches b ON b.id=c.batch
                   JOIN feishu_documents d ON d.id=b.document
                   WHERE r.published_ref=? AND s.published_by IS NOT NULL AND d.space=? ORDER BY c.id DESC""",
                (ref, WORKSPACE),
            ).fetchall()
            shared_origin = next((origin for origin in origins if origin["id"] in shared_documents), None)
            if row["id"] not in shared and shared_origin is None:
                return unavailable
            title, url = h.doc_title(row["id"]), None
            if shared_origin is not None:
                title, url = shared_origin["title"], shared_origin["url"]
                change_ids.append(shared_origin["change_id"])
            else:
                source = sources.get(ref, {})
                link = source.get("url")
                if link and document_id(link) in shared_documents:
                    title, url = source["title"], link
            titles[ref] = title
            citations.append(dict(title=title, url=url, body=row["body"], starts=row["starts"], ends=row["ends"]))
        answer = INTERNAL_REF.sub(lambda match: titles.get(match[0], "相关条款"), result["answer"])
        if drafts:
            answer = "当前生效\n" + answer
        change_id = drafts[0]["change_id"] if drafts else next(iter(change_ids), None)
        return dict(answer=answer, amount=result.get("amount"), unit=result.get("unit"),
                    as_of=as_of, citations=citations, pending=drafts, change_id=change_id)
    finally:
        # Group questions do not create project tickets or surface internal traces.
        db.rollback()


def _ask_backend(chat_id, question):
    token = os.environ.get("FEISHU_GROUP_API_TOKEN")
    if not token:
        raise ValueError("请配置 FEISHU_GROUP_API_TOKEN")
    url = os.environ.get("FEISHU_GROUP_QA_URL", "http://127.0.0.1:8000/api/ask")
    request = Request(url, encode(dict(actor=READER, workspace=WORKSPACE, question=question)).encode(),
                      {"Content-Type": "application/json", "X-Feishu-Group-Id": chat_id,
                       "X-Feishu-Group-Token": token}, method="POST")
    with urlopen(request, timeout=10) as response:
        return json.load(response)["result"]


def _card(result):
    base = urlsplit(os.environ.get("FEISHU_WORKBENCH_URL", ""))
    if base.scheme != "https" or not base.netloc:
        raise ValueError("请配置可在飞书打开的 HTTPS FEISHU_WORKBENCH_URL")
    params, anchor = {"tab": "governance", "workspace": WORKSPACE}, ""
    label = "打开青禾审计工作台"
    if change := result.get("change_id"):
        params["change"] = change
        anchor = f"feishu-change-{change}"
        label = "查看变更 Diff 与审批详情 →"
    url = urlunsplit((base.scheme, base.netloc, base.path or "/", urlencode(params), anchor))

    def text(content):
        return {"tag": "plain_text", "content": INTERNAL_REF.sub("相关条款", content)}

    def label_time(value):
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M") if "T" in value else value

    headline = "青禾补贴问答"
    if result.get("amount") is not None:
        headline += f" · {result['amount']} 元/{result['unit']}"
    elements = [{"tag": "div", "text": text(result["answer"][:1300])}]
    if result["citations"]:
        source = result["citations"][0]
        window = f"{label_time(source['starts'])} 起"
        if source["ends"]:
            window += f" 至 {label_time(source['ends'])} 前"
        elements.append({"tag": "div", "text": text(
            f"适用时间（北京时间） {window}\n查询时点 {label_time(result['as_of'])}")})
        elements.extend({"tag": "div", "text": text(
            f"依据  {item['title']}\n{item['body'][:400]}")}
            for item in result["citations"][:3])
    links = {}
    for item in result["citations"]:
        if item["url"]:
            links[item["url"]] = item["title"]
    for item in result.get("pending", []):
        elements.append({"tag": "div", "text": text(
            f"⚠️ 文档已有变更，待负责人核准\n飞书记录的编辑者：{item['editor']}\n{item['text']}")})
        links[item["url"]] = item["title"]
    for link, title in links.items():
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "type": "default", "text": text(title), "url": link},
        ]})
    elements.append({"tag": "action", "actions": [
        {"tag": "button", "type": "default", "text": text(label), "url": url},
    ]})
    return {"config": {"wide_screen_mode": True},
            "header": {"template": "blue" if result["citations"] else "grey", "title": text(headline)},
            "elements": elements}


def process_message(db, client):
    row = db.execute(
        """SELECT * FROM feishu_bot_messages WHERE status='verified' AND ready_at<=?
           ORDER BY ready_at LIMIT 1""", (time(),)
    ).fetchone()
    if row is None:
        return False
    try:
        if row["chat_id"] != os.environ.get("FEISHU_GROUP_ID"):
            with db:
                db.execute("UPDATE feishu_bot_messages SET status='ignored' WHERE message_id=?",
                           (row["message_id"],))
            return True
        client.reply_card(row["message_id"], _card(_ask_backend(row["chat_id"], row["question"])))
        with db:
            db.execute("UPDATE feishu_bot_messages SET status='sent',last_error=NULL WHERE message_id=?",
                       (row["message_id"],))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        with db:
            db.execute(
                """UPDATE feishu_bot_messages SET attempts=attempts+1,ready_at=?,last_error=?
                   WHERE message_id=? AND status='verified'""",
                (time() + min(300, 2 ** min(row["attempts"] + 1, 9)),
                 str(exc)[:500], row["message_id"]),
            )
    return True


def due_in(db):
    row = db.execute(
        "SELECT min(ready_at) FROM feishu_bot_messages WHERE status='verified'"
    ).fetchone()
    return max(0, row[0] - time()) if row[0] is not None else None
