"""Feishu group questions routed through the existing project harness."""

from contextlib import closing
from datetime import datetime
from hmac import compare_digest
import json
import logging
import os
import re
from time import time
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .feishu import SOURCE_LOOKUP, FeishuError, document_id, is_history_question
from .feishu_group_sources import discover
from .feishu_rules import pending_rules
from .harness import TZ, encode, instant
from .source_authority import source_authority
from .tool_agent import ToolCallingChatModel, relevant_clause

MESSAGE_EVENT = "im.message.receive_v1"
WORKSPACE = "qinghe"
READER = "q_reader"
UNAVAILABLE = "当前没有可在本群确认的规则。请联系项目负责人。"
INTERNAL_REF = re.compile(r"\b[A-Z]+\d+#[a-z]+\b")
DEMO_PREFIX = re.compile(r"^联展(?:演练)?[：:\s]+")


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


def _shared_refs(h, shared, documents, project):
    """Map each publishable clause to its group-visible source."""
    refs = {}
    blocks = {}
    for row in h.db.execute("""SELECT d.id,d.title,d.url,d.space,b.body FROM feishu_documents d
                               JOIN feishu_blocks b ON b.document=d.id"""):
        if row["id"] in documents:
            blocks[row["space"], "".join(row["body"].split())] = row
    for row in h.db.execute("""SELECT c.ref,c.doc,c.body,d.space FROM chunks c JOIN docs d ON d.id=c.doc
                               WHERE d.space IN (?, 'team') AND d.visibility='space_member'""", (project,)):
        if row["doc"] in shared:
            refs[row["ref"]] = (row["doc"], None)
        if row["doc"] in h.docs:
            block = blocks.get((row["space"], "".join(row["body"].split())))
            if block:
                refs[row["ref"]] = ("docx:" + block["id"], block)
    for row in h.db.execute("""SELECT c.ref,s.document AS id,s.title,s.url FROM feishu_indexed_sources s
                               JOIN docs d ON d.id=s.indexed_doc JOIN chunks c ON c.doc=d.id
                               WHERE d.space IN (?, 'team') AND d.visibility='space_member'""", (project,)):
        if row["id"] in documents:
            refs[row["ref"]] = ("docx:" + row["id"], row)
    for row in h.db.execute("""SELECT r.published_ref,d.id,d.title,d.url,c.id AS change_id
                               FROM raw_candidates r JOIN feishu_review_sources s ON s.candidate=r.id
                               JOIN feishu_changes c ON c.id=s.change_id JOIN feishu_batches b ON b.id=c.batch
                               JOIN feishu_documents d ON d.id=b.document WHERE s.published_by IS NOT NULL
                               AND d.space IN (?, 'team')""", (project,)):
        if row["id"] in documents:
            refs[row["published_ref"]] = ("docx:" + row["id"], row)
    for row in h.db.execute("""SELECT r.published_ref,a.shared_source FROM feishu_feedback f
                               JOIN raw_candidates r ON r.id=f.candidate JOIN feishu_answer_context a
                               ON a.message_id=f.message_id JOIN feishu_bot_messages m ON m.message_id=f.message_id
                               WHERE f.decision='published' AND m.chat_id=?""", (os.getenv("FEISHU_GROUP_ID"),)):
        if row["shared_source"] in shared:
            refs[row["published_ref"]] = (row["shared_source"], "feedback")
    return refs


def group_answer(h, question):
    as_of = instant(datetime.now(TZ).isoformat())
    unavailable = dict(answer=UNAVAILABLE, as_of=as_of, citations=[], pending=[])
    shared = {s.strip() for s in os.getenv("FEISHU_GROUP_SHARED_DOCS", "").split(",") if s.strip()}
    folder = os.getenv("FEISHU_GROUP_SOURCE_FOLDER", "").strip()
    if folder:
        # Qinghe keeps its explicitly shared built-in or owner-approved sources.
        qinghe = {row["id"] for row in h.db.execute("SELECT id FROM feishu_documents WHERE space=?", (WORKSPACE,))}
        shared = {key for key in shared if key in h.docs and h.docs[key]["space"] == WORKSPACE
                  or key.startswith("docx:") and key[5:] in qinghe}
        try:
            discovered = discover(h, folder)
        except (FeishuError, ValueError, KeyError):
            logging.exception("无法同步群资料文件夹")
            return dict(unavailable, answer="暂时无法核对群资料权限，请稍后重试。")
        shared.update("docx:" + doc for doc, _ in discovered)
        bindings = {space for _, space in discovered}
        if shared - {"docx:" + doc for doc, _ in discovered}:
            bindings.add(WORKSPACE)
    else:
        bindings = {p.strip() for p in os.getenv("FEISHU_GROUP_PROJECTS", WORKSPACE).split(",")}
    shared_documents = {s[5:] for s in shared if s.startswith("docx:")}
    names = {key: space["name"] for key, space in h.m["spaces"].items() if key != "team"}
    if "松果" not in names.values():
        names["songguo"] = "松果"
    projects = [p for p in names if p in bindings and p in h.m["spaces"]]
    mentions = [p for p, name in names.items() if name in question]
    for p in mentions:
        if p not in projects:
            return dict(unavailable, answer=f"当前群未授权或未绑定【{names[p]}】项目资料，无法确认{names[p]}规则。")
    choices = mentions or projects
    if len(choices) > 1:
        return dict(unavailable, answer="请问你查的是" + "还是".join(names[p] for p in choices) + "项目？")
    if not choices or not question.strip() or not shared or is_history_question(question):
        return unavailable
    project = choices[0]
    db = h.db
    try:
        visible = _shared_refs(h, shared, shared_documents, project)
        if SOURCE_LOOKUP.match(question):
            trace = h.ask("dual", project, question, as_of, mode="template", group_refs=visible)
        elif h.model is None:
            key = os.getenv("FEISHU_GROUP_API_KEY", "").strip() or os.getenv("DEEPSEEK_API_KEY", "").strip()
            if not key:
                return dict(unavailable, answer="群问答模型未配置，暂时无法核实规则。")
            with closing(ToolCallingChatModel.connect(key)) as model:
                h.model = model
                try:
                    trace = h.ask("dual", project, question, as_of, mode="auto", group_refs=visible)
                finally:
                    h.model = None
        else:
            trace = h.ask("dual", project, question, as_of, mode="auto", group_refs=visible)
        result = trace["result"]
        refs = list(dict.fromkeys(ref for key in ("citations", "advisory_citations", "decisive_citations")
                                  for ref in (result.get(key) or [])))
        status = result.get("status")
        if result.get("space") != project or status not in ("answer", "clarify", "need_evidence"):
            return unavailable
        reference_only = result.get("reference_only", False)
        drafts = [] if reference_only else [
            d for d in pending_rules(db, project, result.get("family"), question, shared_documents)
            if relevant_clause(question, d["text"])
        ]
        tool_rounds = sum(e["step"] == "model_output" and bool(e.get("tool_calls"))
                          for e in trace["events"])
        if status != "answer":
            message = result["answer"] if status == "clarify" else "现有有效证据不足，暂时无法确认这项规则。"
            response = dict(unavailable, answer=message, tool_rounds=tool_rounds)
            if drafts and status == "need_evidence":
                response.update(answer="没有查到已生效的对应规则。", pending=drafts,
                                change_id=drafts[0]["change_id"])
            return response
        if not refs:
            return unavailable
        citations, change_ids = [], []
        titles, share_keys, feedback_refs = {}, {}, set()
        for ref in refs:
            row = db.execute(
                """SELECT d.id,d.space,d.source_type,d.visibility,c.body,
                          coalesce(w.starts,c.starts,d.recorded_on) AS starts,w.ends
                   FROM chunks c JOIN docs d ON d.id=c.doc LEFT JOIN rule_windows w ON w.ref=c.ref
                   WHERE c.ref=?""", (ref,),
            ).fetchone()
            if not row or row["space"] not in (project, "team") or row["visibility"] != "space_member":
                return unavailable
            if ref not in visible:
                return unavailable
            share_keys[ref], origin = visible[ref]
            title, url = h.doc_title(row["id"]), None
            if origin == "feedback":
                title = "用户反馈 · 负责人核准"
            elif origin is not None:
                title, url = origin["title"], origin["url"]
                if "change_id" in origin.keys():
                    change_ids.append(origin["change_id"])
            titles[ref] = title
            if not reference_only and row["space"] == project == WORKSPACE:
                feedback_refs.add(ref)
            paragraph = None
            if url:
                doc = document_id(url)
                positions = db.execute(
                    """SELECT DISTINCT f.position FROM feishu_blocks f
                       WHERE f.document=? AND (f.body=? OR EXISTS (
                         SELECT 1 FROM feishu_changes c JOIN feishu_batches b ON b.id=c.batch
                         WHERE b.document=f.document AND c.block_id=f.block_id
                           AND (c.before=? OR c.after=?)))""",
                    (doc, row["body"], row["body"], row["body"]),
                ).fetchall()
                if len(positions) == 1:
                    paragraph = positions[0]["position"] + 1
            citations.append(dict(title=title, url=url, body=row["body"], starts=row["starts"],
                                  ends=row["ends"], paragraph=paragraph,
                                  **source_authority(row["source_type"])))
        answer = INTERNAL_REF.sub(lambda match: titles.get(match[0], "相关条款"), result["answer"])
        if drafts:
            answer = "当前生效\n" + answer
        change_id = drafts[0]["change_id"] if drafts else next(iter(change_ids), None)
        decisive = result.get("decisive_citations") or result.get("citations") or []
        feedback = ({"ref": decisive[0], "shared_source": share_keys[decisive[0]]}
                    if len(decisive) == 1 and decisive[0] in feedback_refs else None)
        return dict(answer=answer, amount=result.get("amount"), unit=result.get("unit"),
                    as_of=as_of, citations=citations, pending=drafts, change_id=change_id,
                    feedback=feedback, tool_rounds=tool_rounds, project=names[project], workspace=project,
                    reference_only=reference_only)
    finally:
        # Group questions do not create project tickets or surface internal traces.
        db.rollback()


def group_demo_answer(h, question):
    """Answer from the isolated group-visible demonstration index."""
    from .harness import execute

    as_of = instant(datetime.now(TZ).isoformat())
    fallback = dict(as_of=as_of, citations=[], pending=[], demo=True)
    if any(source["visibility"] != "space_member" or not source.get("feishu_url")
           for source in h.docs.values()):
        return dict(fallback, answer="联展资料的群共享范围需要重新确认。")
    if not question.strip():
        return dict(fallback, answer="请在「联展：」后输入演练问题。")
    if h.model is None:
        return dict(fallback, answer="联展资料已接入，当前未配置联展问答模型。")
    trace = execute(h.db, h, "ask", actor="dual", workspace=None, question=question,
                    as_of=as_of, release="R0", mode="tool_agent")
    result = trace["result"]
    citations, titles = [], {}
    for ref in result.get("citations") or []:
        doc_id = ref.split("#", 1)[0]
        source = h.docs.get(doc_id)
        if not source or source["visibility"] != "space_member" or not source.get("feishu_url"):
            return dict(fallback, answer="没有可在本群引用的正式依据。")
        titles[ref] = source["title"]
        citations.append(dict(title=source["title"], url=source["feishu_url"],
                              **source_authority(source["source_type"])))
    return dict(fallback,
                answer=INTERNAL_REF.sub(lambda match: titles.get(match[0], "相关条款"), result["answer"]),
                project=h.m["spaces"].get(result.get("space"), {}).get("name"), citations=citations,
                amount=result.get("amount"), unit=result.get("unit"),
                tool_rounds=sum(event["step"] == "model_output" and bool(event.get("tool_calls"))
                                for event in trace["events"]))


def _ask_backend(chat_id, question):
    token = os.environ.get("FEISHU_GROUP_API_TOKEN")
    if not token:
        raise ValueError("请配置 FEISHU_GROUP_API_TOKEN")
    url = os.environ.get("FEISHU_GROUP_QA_URL", "http://127.0.0.1:8000/api/ask")
    request = Request(url, encode(dict(actor=READER, question=question)).encode(),
                      {"Content-Type": "application/json", "X-Feishu-Group-Id": chat_id,
                       "X-Feishu-Group-Token": token}, method="POST")
    with urlopen(request, timeout=180) as response:
        return json.load(response)["result"]


def _card(result, message_id=None):
    def text(content):
        return {"tag": "plain_text", "content": INTERNAL_REF.sub("相关条款", content)}

    def label_time(value):
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M") if "T" in value else value

    answer = text(result["answer"][:1300])
    if type(result.get("amount")) is int and result.get("unit"):
        amount = rf"(?<!\d){result['amount']}\s*元(?:[/／]{re.escape(result['unit'])})?"
        safe_answer = re.sub(r"([\\*_[\]<>])", r"\\\1", answer["content"])
        answer = {"tag": "lark_md", "content": re.sub(amount, r"**\g<0>**", safe_answer, count=1)}
    elements = []
    if result.get("reference_only"):
        elements.append({"tag": "div", "text": text("飞书原文快照 · 供查阅")})
    elif result.get("demo"):
        project = f" · {result['project']}" if result.get("project") else ""
        elements.append({"tag": "div", "text": text(f"联展演练{project} · 模拟材料")})
    elif result["citations"]:
        source = result["citations"][0]
        window = f"{label_time(source['starts'])} 起"
        if source["ends"]:
            window += f" 至 {label_time(source['ends'])} 前"
        elements.append({"tag": "div", "text": text(
            f"🟢 生效中 · 项目[{result.get('project', '青禾')}] | 适用时间（北京时间） 自 {window}执行\n查询时点 {label_time(result['as_of'])}")})
    elements.append({"tag": "div", "text": answer})
    if result["citations"]:
        for item in result["citations"][:4 if result.get("demo") else 3]:
            paragraph = f"第 {item['paragraph']} 段" if item.get("paragraph") else ""
            label = f" · {item['source_label']} {item['source_weight']}/4" if item.get("source_label") else ""
            excerpt = "\n" + item["body"][:400] if item.get("body") else ""
            elements.append({"tag": "div", "text": text(
                f"📎 依据来源：《{item['title']}》{paragraph}{label}{excerpt}")})
    links = {}
    for item in result["citations"]:
        if item["url"]:
            links[item["url"]] = item["title"]
    for item in result.get("pending", []):
        elements.append({"tag": "div", "text": text(
            f"⚠️ 变更预警：《{item['title']}》待负责人核准，尚未生效\n"
            f"飞书记录的编辑者：{item['editor']}\n{item['text']}")})
        links[item["url"]] = item["title"]
    if result.get("tool_rounds", 0) > (0 if result.get("demo") else 1):
        elements.append({"tag": "note", "elements": [
            text(f"🔍 检索轨迹：共 {result['tool_rounds']} 轮 Tool Calling"),
        ]})
    actions = [{"tag": "button", "type": "default", "text": text("📄 查看飞书原文"), "url": link}
               for link in links]
    if (workbench := os.environ.get("FEISHU_WORKBENCH_URL", "").strip()) and not result.get("demo"):
        base = urlsplit(workbench)
        if base.scheme != "https" or not base.netloc:
            raise ValueError("请配置可在飞书打开的 HTTPS FEISHU_WORKBENCH_URL")
        params, anchor = {"tab": "governance", "workspace": result.get("workspace", WORKSPACE)}, ""
        if change := result.get("change_id"):
            params["change"] = change
            anchor = f"feishu-change-{change}"
        url = urlunsplit((base.scheme, base.netloc, base.path or "/", urlencode(params), anchor))
        actions.append({"tag": "button", "type": "default", "text": text("🔍 查看工作台 Diff 与 Trace"),
                        "url": url})
    if message_id and result.get("feedback"):
        actions.append({"tag": "button", "type": "default", "text": text("🚩 反馈有误"),
                        "value": {"action": "open_rule_feedback", "message_id": message_id}})
    if actions:
        elements.append({"tag": "action", "actions": actions})
    return {"config": {"wide_screen_mode": True, "update_multi": False},
            "header": {"template": ("orange" if result.get("pending") else
                                    "green" if result["citations"] and not result.get("reference_only") else "grey"),
                       "title": text("项目规则助手")},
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
        result = _ask_backend(row["chat_id"], row["question"])
        if feedback := result.get("feedback"):
            with db:
                db.execute(
                    """INSERT INTO feishu_answer_context(message_id,ref,shared_source) VALUES(?,?,?)
                       ON CONFLICT(message_id) DO NOTHING""",
                    (row["message_id"], feedback["ref"], feedback["shared_source"]),
                )
        client.reply_card(row["message_id"], _card(result, row["message_id"]))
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
