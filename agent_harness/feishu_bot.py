"""Feishu group questions routed through the existing project harness."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
import logging
import os
import re
import sqlite3
from time import time
from urllib.request import Request, urlopen

from .feishu import (
    SOURCE_LOOKUP,
    FeishuError,
    document_id,
    escape_lark_md,
    is_history_question,
    workbench_url,
)
from .feishu_group_sources import discover, source_settings
from .feishu_rules import pending_rules
from .harness import Harness, TZ, encode, instant, tokens
from .source_authority import source_authority
from .tool_agent import ToolCallingChatModel, relevant_clause

MESSAGE_EVENT = "im.message.receive_v1"
UNAVAILABLE = "当前没有可在本群确认的规则。请联系项目负责人。"
PERMISSION_UNAVAILABLE = "暂时无法核对群资料权限，请稍后重试。"
FOLDER_ACCESS_DENIED = 1061004
INTERNAL_REF = re.compile(r"\b[A-Z]+\d+#[a-z]+\b")
DEMO_PREFIX = re.compile(r"^联展(?:演练)?[：:\s]+")
CONTINUATION_SECONDS = 15 * 60
MAX_EFFECTIVE_QUESTION = 4000
SUPPLEMENT = re.compile(r"^补充\s*[：:]\s*")
CASE_REQUEST = re.compile(
    r"踩坑|教训|超支案例|复盘|历史.{0,8}(?:案例|个案|记录|事件)"
    r"|(?:以往|过去|去年|前年|往年).{0,12}(?:出现过|发生过|案例|出过)"
)
CASE_MARKERS = ("踩坑", "复盘", "教训", "超支", "事故", "个案", "案例")
CASE_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年")
COMPARE_PROJECTS = re.compile(
    r"分别|各自|对比|^(?:(?:请|帮我)\s*)?比较(?:一下)?|有什么(?:不同|区别)|有何(?:不同|区别)|区别是什么|差异"
)
QUOTED_TERMS = re.compile(r"[“「『]([^”」』\r\n]{2,40})[”」』]")
HELP_COMMAND = re.compile(
    r"^(?:帮助|help|使用说明|使用指南|怎么用|怎么使用|如何使用|你能做什么|你会什么|功能介绍|菜单|指南)[\s。！？!?~～]*$",
    re.IGNORECASE,
)
CAPTURE_QUESTION_BLOCK = re.compile(
    r"[？?]|什么|哪些|多少|吗|怎么|如何|谁|为什么|为何|哪里|哪[条个段]|是否|能否|可否|可以不"
)
_CAPTURE_VERB = r"(?:沉淀|收录|归档|记[录下]|总结|整理)"
_CAPTURE_NOUN = r"(?:结论|规则|口径|决议|决定|条款|约定|共识)"
CAPTURE_COMMAND = re.compile(
    rf"^(?:(?:请|麻烦|帮我|帮忙|把|将).{{0,14}}?)?"
    rf"(?:{_CAPTURE_VERB}[^。！？?\n]{{0,14}}{_CAPTURE_NOUN}"
    rf"|{_CAPTURE_NOUN}[^。！？?\n]{{0,10}}{_CAPTURE_VERB})"
    rf"(?:一下|下来|入库|吧|呗|哦|了)?[\s。！!~～]*$"
)


def is_help_command(question):
    text = (question or "").strip()
    return not text or bool(HELP_COMMAND.fullmatch(text))


def is_capture_command(question):
    text = (question or "").strip()
    if not text or len(text) > 40 or CAPTURE_QUESTION_BLOCK.search(text):
        return False
    return bool(CAPTURE_COMMAND.fullmatch(text))


def _help_result():
    as_of = instant(datetime.now(TZ).isoformat())
    guide = (
        "你可以直接在群里 @我 查规则、查原文或沉淀讨论结论：\n"
        "1. **查现行规则**：`@我 青禾普通场次的现场物料每场上限多少？`\n"
        "2. **跨项目对比**：`@我 青禾和云帆的物料上限分别是多少？`\n"
        "3. **查原始段落**：`@我 查原文：物料采购`\n"
        "4. **沉淀群聊结论**：讨论定案后发送 `@我 沉淀上述结论`\n"
        "5. **发现规则过时**：点击回答卡片底部的「🚩 反馈有误」直接提交纠错"
    )
    return dict(help=True, answer=guide, as_of=as_of, citations=[], pending=[])

def group_actor():
    return os.getenv("FEISHU_GROUP_ACTOR", "dual").strip()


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
    question = question.strip() or "帮助"
    received_at = time()
    with db:
        inserted = db.execute(
            """INSERT INTO feishu_bot_messages(message_id,chat_id,question,ready_at,status)
               VALUES(?,?,?,?,'verified') ON CONFLICT(message_id) DO NOTHING""",
            (message_id, chat_id, question[:2000], received_at),
        ).rowcount == 1
        sender_id = (sender.get("sender_id") or {}).get("open_id")
        if inserted and isinstance(sender_id, str) and sender_id:
            db.execute(
                """INSERT INTO feishu_message_turns(message_id,sender_id,topic_id,parent_id,received_at)
                   VALUES(?,?,?,?,?)""",
                (message_id, sender_id, message.get("thread_id") or message.get("root_id"),
                 message.get("parent_id"), received_at),
            )
        return inserted


def _previous_turn(db, chat_id, message_id, question):
    return db.execute(
        """SELECT m.message_id,t.effective_question,t.clarification,cur.topic_id,cur.parent_id
           FROM feishu_message_turns cur
           JOIN feishu_bot_messages incoming ON incoming.message_id=cur.message_id
           JOIN feishu_message_turns t ON t.sender_id=cur.sender_id
           JOIN feishu_bot_messages m ON m.message_id=t.message_id AND m.chat_id=incoming.chat_id
           WHERE cur.message_id=? AND incoming.chat_id=? AND incoming.question=?
             AND incoming.status='verified' AND m.status='sent'
             AND t.rowid<cur.rowid AND t.received_at>=cur.received_at-?
             AND (cur.parent_id IN (t.reply_id,t.message_id)
                  OR cur.topic_id IN (t.topic_id,t.message_id)
                  OR (cur.topic_id IS NULL AND cur.parent_id IS NULL
                      AND t.topic_id IS NULL AND t.parent_id IS NULL))
           ORDER BY CASE WHEN cur.parent_id IN (t.reply_id,t.message_id) THEN 0 ELSE 1 END,
                    t.rowid DESC LIMIT 1""",
        (message_id, chat_id, question, CONTINUATION_SECONDS),
    ).fetchone()


def _continue_question(h, question, previous):
    clarification = json.loads(previous["clarification"])
    names = {key: space["name"] for key, space in h.m["spaces"].items() if key != "team"}
    explicit = previous["topic_id"] or previous["parent_id"] or SUPPLEMENT.match(question)
    details = SUPPLEMENT.sub("", question).strip()
    projects = [key for key, name in names.items() if name in details]
    scope = clarification.get("workspace")
    if len(projects) > 1 or (scope and projects and scope not in projects):
        return None
    if options := clarification.get("projects"):
        if not projects or projects[0] not in options:
            return None
        name = names[projects[0]]
        selector = re.fullmatch(r"(?:是|选|查)?\s*" + re.escape(name)
                                + r"\s*(?:项目)?\s*(?:的)?[\s。！？!?，,]*", details)
        if not explicit and not selector:
            return None
        if selector:
            details = f"本次查{name}项目。"
        else:
            details = f"{details}\n本次查{name}项目。"
    elif not explicit or not details:
        return None
    effective = f'{previous["effective_question"]}\n补充：{details}'
    return effective if len(effective) <= MAX_EFFECTIVE_QUESTION else None


def group_message_answer(h, chat_id, message_id, question):
    previous = _previous_turn(h.db, chat_id, message_id, question) if message_id else None
    continued_from = None
    conflict_run = None
    if previous and previous["clarification"] and previous["effective_question"] and not DEMO_PREFIX.match(question):
        if effective := _continue_question(h, question, previous):
            question = effective
            continued_from = previous["message_id"]
            conflict_run = json.loads(previous["clarification"]).get("conflict_run")
    result = group_answer(h, question, continue_from=conflict_run) if conflict_run else group_answer(h, question)
    if message_id:
        result.update(effective_question=question, continued_from=continued_from)
    return result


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
    for row in h.db.execute("""SELECT c.ref,s.document AS id,s.title,s.url FROM feishu_source_versions s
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
        if row["shared_source"] in shared or str(row["shared_source"]).startswith("discussion:"):
            refs[row["published_ref"]] = (row["shared_source"], "feedback")
    for row in h.db.execute(
        """SELECT r.message_id, r.candidates FROM feishu_discussion_reviews r
           JOIN feishu_bot_messages m ON m.message_id=r.message_id
           WHERE r.project=? AND m.chat_id=?""",
        (project, os.getenv("FEISHU_GROUP_ID")),
    ):
        for candidate_id in json.loads(row["candidates"]):
            published = h.db.execute(
                "SELECT published_ref FROM raw_candidates WHERE id=? AND state='published' AND published_ref IS NOT NULL",
                (candidate_id,),
            ).fetchone()
            if published:
                refs[published["published_ref"]] = ("discussion:" + row["message_id"], "discussion")
    return refs


def _case_question(question):
    if SOURCE_LOOKUP.match(question):
        return question, ""
    parts = re.split(
        r"[？?。！!；;\n]+|(?:[，,]|以及|另外|顺便)(?=\s*(?:去年|前年|往年|历史|以往|过去|此前|(?:19|20)\d{2}\s*年))",
        question,
    )
    cases = [part.strip() for part in parts if CASE_REQUEST.search(part)]
    if not cases:
        return question, ""
    current = [part.strip() for part in parts if part.strip() and not CASE_REQUEST.search(part)]
    if all(re.fullmatch(r"补充[：:]\s*本次查.+项目", part) for part in current):
        current = []
    return "。".join(current), "。".join(cases)


def _group_cases(h, project, question, as_of, visible):
    if not visible:
        return []
    at = datetime.fromisoformat(as_of)
    years = {int(year) for year in CASE_YEAR.findall(question)}
    for cue, offset in (("去年", 1), ("前年", 2)):
        if cue in question:
            years.add(at.year - offset)
    scope, params = h._readable(group_actor(), h._release()["seq"], project)
    refs = ",".join("?" for _ in visible)
    markers = " OR ".join("c.body LIKE ?" for _ in CASE_MARKERS)
    scope += (f" AND d.space=? AND d.visibility='space_member' AND c.ref IN ({refs})"
              " AND d.source_type IN ('case','archived','feishu_baseline','minutes','chat')"
              f" AND (d.source_type='case' OR ({markers}))")
    rows = h._rank(" ".join((question, *CASE_MARKERS, *(str(year) for year in sorted(years)))),
                   scope, (*params, project, *visible, *(f"%{marker}%" for marker in CASE_MARKERS)))
    cases = []
    for row in rows:
        body = row["body"]
        if len(body.strip()) < 25 or not relevant_clause(question, body):
            continue
        if years and not years.intersection(int(year) for year in CASE_YEAR.findall(body)):
            continue
        source, origin = visible[row["ref"]]
        title = origin["title"] if origin and origin != "feedback" else h.doc_title(source)
        url = origin["url"] if origin and origin != "feedback" else None
        cases.append(dict(title=title, url=url, body=body[:400], **source_authority("case")))
        if len(cases) == 2:
            break
    return cases


def _comparison_context(h, question, names, visible, as_of):
    query = question
    for name in names:
        query = query.replace(name, "")
    terms = set(tokens(query))
    if not terms or not visible:
        return None
    scope, params = h._readable(group_actor(), h._release()["seq"])
    refs = ",".join("?" for _ in visible)
    scope += (f" AND d.visibility='space_member' AND d.source_type='minutes' AND c.ref IN ({refs})"
              " AND coalesce((SELECT w.starts FROM rule_windows w WHERE w.ref=c.ref),c.starts,d.recorded_on)<=?"
              " AND NOT EXISTS (SELECT 1 FROM rule_windows w WHERE w.ref=c.ref AND w.ends<=?)")
    for row in h._rank(query, scope, (*params, *visible, as_of, as_of)):
        body = row["body"]
        if all(name in body for name in names) and len(terms.intersection(tokens(body))) >= 2:
            phrases = QUOTED_TERMS.findall(body)
            if phrases:
                source, origin = visible[row["ref"]]
                origin = None if origin in ("feedback", "discussion") else origin
                return phrases, dict(title=origin["title"] if origin else h.doc_title(source),
                                     url=origin["url"] if origin else None, body=body,
                                     **source_authority("minutes"))
    return None


def _group_comparison(h, question, as_of, projects, names, shared, shared_documents):
    labels = [names[project] for project in projects]
    visible = {project: _shared_refs(h, shared, shared_documents, project) for project in projects}
    context = _comparison_context(h, question, labels,
                                  {ref: source for refs in visible.values() for ref, source in refs.items()}, as_of)
    name_pattern = "(?:" + "|".join(map(re.escape, labels)) + ")"
    joined_names = re.compile(rf"{name_pattern}(?:\s*(?:和|与|及|跟|、)\s*{name_pattern})+")
    answers, citations, additional_citations, pending, cases = [], [], [], [], []
    tool_rounds = 0
    for project, label in zip(projects, labels):
        scoped_question = joined_names.sub(label, question)
        scoped_question = COMPARE_PROJECTS.sub("", scoped_question)
        scoped_question += f"\n本次查{label}项目。"
        if context:
            scoped_question += "\n请核对本项目手册中与「" + "」「".join(context[0]) + "」对应的条款。"
        result = _group_project_answer(h, scoped_question, as_of, project, label, visible[project], shared_documents)
        answers.append(f"【{label}】{result['answer']}")
        citations.extend(result["citations"][:1])
        additional_citations.extend(result["citations"][1:])
        pending.extend(result["pending"])
        cases.extend(result.get("historical_cases", []))
        tool_rounds += result.get("tool_rounds", 0)
    return dict(answer="\n\n".join(answers), as_of=as_of, citations=citations + additional_citations, pending=pending,
                historical_cases=cases, comparison=True, tool_rounds=tool_rounds,
                advisory_sources=[context[1]] if context and citations else [])


def group_answer(h, question, *, continue_from=None):
    as_of = instant(datetime.now(TZ).isoformat())
    unavailable = dict(answer=UNAVAILABLE, as_of=as_of, citations=[], pending=[])
    shared = {s.strip() for s in os.getenv("FEISHU_GROUP_SHARED_DOCS", "").split(",") if s.strip()}
    actor = group_actor()
    members = h.m["actors"].get(actor, {}).get("member", ())
    primary = next((key for key in members if key != "team"), "")
    folder, source_docs = source_settings()
    unavailable_workspaces = set()
    if source_docs or folder:
        if source_docs:
            shared.clear()
        else:
            shared = {key for key in shared if key in h.docs and h.docs[key]["space"] in members}
        try:
            discovered = discover(h, folder, document_urls=source_docs, workspaces=members,
                                  unavailable_workspaces=unavailable_workspaces)
        except (FeishuError, ValueError, KeyError) as exc:
            logging.exception("无法核对飞书群资料")
            if not source_docs and isinstance(exc, FeishuError) and exc.code == FOLDER_ACCESS_DENIED:
                return dict(unavailable, answer="机器人无权读取群资料文件夹。请联系资料负责人检查文件夹共享权限。")
            return dict(unavailable, answer=PERMISSION_UNAVAILABLE)
        bindings = {space for _, space in discovered}
        discovered_keys = {"docx:" + doc for doc, _ in discovered}
        bindings.update(h.docs[key]["space"] for key in shared)
        shared.update(discovered_keys)
    else:
        bindings = {p.strip() for p in os.getenv("FEISHU_GROUP_PROJECTS", primary).split(",")}
    shared_documents = {s[5:] for s in shared if s.startswith("docx:")}
    names = {key: space["name"] for key, space in h.m["spaces"].items() if key != "team"}
    projects = [p for p in names if p in bindings and p in members]
    mentions = [p for p, name in names.items() if name in question]
    for p in mentions:
        if p not in projects:
            if p in members and (p in unavailable_workspaces or None in unavailable_workspaces):
                return dict(unavailable, answer=PERMISSION_UNAVAILABLE)
            return dict(unavailable, answer=f"当前群未授权或未绑定【{names[p]}】项目资料，无法确认{names[p]}规则。")
    if len(mentions) > 1:
        focus, status = h._scope(actor, None, question)
        if status == "ok":
            mentions = [focus]
        elif shared and not is_history_question(question) and COMPARE_PROJECTS.search(question):
            return _group_comparison(h, question, as_of, mentions, names, shared, shared_documents)
    choices = mentions or projects
    if len(choices) > 1:
        return dict(unavailable, answer="请问你查的是" + "还是".join(names[p] for p in choices) + "项目？",
                    clarification={"projects": choices, "project_names": {p: names[p] for p in choices}})
    if not choices or not question.strip() or not shared or is_history_question(question):
        return unavailable
    project = choices[0]
    visible = _shared_refs(h, shared, shared_documents, project)
    return _group_project_answer(h, question, as_of, project, names[project], visible, shared_documents,
                                 continue_from=continue_from)


def _group_project_answer(h, question, as_of, project, label, visible, shared_documents, *, continue_from=None):
    unavailable = dict(answer=UNAVAILABLE, as_of=as_of, citations=[], pending=[])
    db = h.db
    try:
        current_question, case_question = _case_question(question)
        if case_question:
            case_query = question if re.search(r"这[项类种]|该项|上述|同类|此类", case_question) else case_question
            cases = _group_cases(h, project, case_query, as_of, visible)
            case_answer = ("历史复盘（供参考）\n" + "\n\n".join(case["body"] for case in cases)
                           if cases else "在本群可用资料中，没有找到符合所问时间和事项的历史案例。")
            if not current_question:
                return dict(unavailable, answer=case_answer, historical_cases=cases,
                            project=label, workspace=project)
            unavailable.update(historical_cases=cases)
            question = current_question
        else:
            case_answer = ""

        def with_cases(answer):
            return f"{answer}\n\n{case_answer}" if case_answer else answer

        fallback = dict(unavailable, answer=with_cases(UNAVAILABLE))
        if SOURCE_LOOKUP.match(question):
            trace = h.ask(group_actor(), project, question, as_of, mode="template", group_refs=visible)
        elif h.model is None:
            key = os.getenv("FEISHU_GROUP_API_KEY", "").strip() or os.getenv("DEEPSEEK_API_KEY", "").strip()
            if not key:
                return dict(unavailable, answer=with_cases("群问答模型未配置，暂时无法核实规则。"))
            with closing(ToolCallingChatModel.connect(key)) as model:
                h.model = model
                try:
                    trace = h.ask(group_actor(), project, question, as_of, mode="auto", group_refs=visible, continue_from=continue_from)
                finally:
                    h.model = None
        else:
            trace = h.ask(group_actor(), project, question, as_of, mode="auto", group_refs=visible, continue_from=continue_from)
        result = trace["result"]
        reference_lookup = False
        if result.get("status") == "need_evidence" and not SOURCE_LOOKUP.match(question):
            placeholders = ",".join("?" for _ in visible) or "NULL"
            sources = {row["ref"]: row["source_type"] for row in db.execute(
                f"""SELECT c.ref,d.source_type FROM chunks c JOIN docs d ON d.id=c.doc
                    WHERE d.space=? AND c.ref IN ({placeholders})""", (project, *visible),
            )}
            snapshots = {ref: visible[ref] for ref, kind in sources.items() if kind == "feishu_baseline"}
            if snapshots and not {"sop", "policy"}.intersection(sources.values()):
                reference = h.ask(group_actor(), project, "查原文：" + question, as_of,
                                  mode="template", group_refs=snapshots)["result"]
                if reference.get("status") == "answer":
                    result, reference_lookup = reference, True
        refs = list(dict.fromkeys(ref for key in ("citations", "advisory_citations", "decisive_citations")
                                  for ref in (result.get(key) or [])))
        status = result.get("status")
        if result.get("space") == project and status == "conflict":
            db.commit()
            conflict_clauses, titles = [], {}
            for ref in refs:
                row = db.execute(
                    """SELECT d.id,c.body,d.source_type
                       FROM chunks c JOIN docs d ON d.id=c.doc
                       WHERE c.ref=?""",
                    (ref,),
                ).fetchone()
                if not row:
                    continue
                origin = visible.get(ref, (None, None))[1]
                title = (
                    "用户反馈 · 负责人核准" if origin == "feedback"
                    else "群聊讨论 · 负责人核准" if origin == "discussion"
                    else origin["title"] if origin is not None
                    else h.doc_title(row["id"])
                )
                url = origin["url"] if origin is not None and origin not in ("feedback", "discussion") else None
                titles[ref] = title
                conflict_clauses.append(dict(
                    title=title, url=url, body=row["body"], **source_authority(row["source_type"]),
                ))
            conflict_answer = INTERNAL_REF.sub(
                lambda match: titles.get(match[0], "相关条款"), result["answer"]
            )
            return dict(
                unavailable,
                answer=with_cases(conflict_answer),
                workspace=project,
                project=label,
                ticket=result["ticket"],
                owner=result.get("owner"),
                conflict_clauses=conflict_clauses,
                clarification={"workspace": project, "conflict_run": trace["run_id"]},
            )
        if result.get("space") != project or status not in ("answer", "clarify", "need_evidence"):
            return fallback
        reference_only = result.get("reference_only", False)
        drafts = [] if reference_only or result.get("purposes") and "requirement" not in result["purposes"] else [
            d for d in pending_rules(db, project, result.get("family"), question.replace(label, " "), shared_documents)
            if relevant_clause(question, d["text"])
        ]
        tool_rounds = sum(e["step"] == "model_output" and bool(e.get("tool_calls"))
                          for e in trace["events"])
        if status != "answer":
            message = result["answer"] if status == "clarify" else "现有有效证据不足，暂时无法确认这项规则。"
            response = dict(unavailable, answer=with_cases(message), tool_rounds=tool_rounds)
            if status == "clarify":
                response["clarification"] = {"workspace": project}
            if drafts and status == "need_evidence":
                response.update(answer=with_cases("没有查到已生效的对应规则。"), pending=drafts,
                                change_id=drafts[0]["change_id"])
            return response
        if not refs:
            return fallback
        citations, change_ids = [], []
        titles, share_keys, feedback_refs = {}, {}, set()
        scope, params = h._readable(group_actor(), h._release(result.get("release"))["seq"],
                                    project, group_refs=visible)
        for ref in refs:
            row = db.execute(
                """SELECT d.id,d.space,d.source_type,d.visibility,c.body,
                          coalesce(w.starts,c.starts,d.recorded_on) AS starts,w.ends
                   FROM chunks c JOIN docs d ON d.id=c.doc LEFT JOIN rule_windows w ON w.ref=c.ref
                   """ + scope + " AND c.ref=?", (*params, ref),
            ).fetchone()
            if not row:
                return fallback
            share_keys[ref], origin = visible[ref]
            title, url = h.doc_title(row["id"]), None
            if origin == "feedback":
                title = "用户反馈 · 负责人核准"
            elif origin == "discussion":
                title = "群聊讨论 · 负责人核准"
            elif origin is not None:
                title, url = origin["title"], origin["url"]
                if "change_id" in origin.keys():
                    change_ids.append(origin["change_id"])
            titles[ref] = title
            if not reference_only and row["space"] == project:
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
        if reference_lookup:
            answer = "当前缺少已核准的适用规则。以下原文供核对适用对象和生效日期。\n\n" + answer
        if drafts:
            answer = "当前生效\n" + answer
        change_id = drafts[0]["change_id"] if drafts else next(iter(change_ids), None)
        decisive = result.get("decisive_citations", result.get("citations")) or []
        feedback = ({"ref": decisive[0], "shared_source": share_keys[decisive[0]]}
                    if len(decisive) == 1 and decisive[0] in feedback_refs else None)
        return dict(answer=with_cases(answer), amount=result.get("amount"), unit=result.get("unit"),
                    as_of=as_of, citations=citations, pending=drafts, change_id=change_id,
                    feedback=feedback, tool_rounds=tool_rounds, project=label, workspace=project,
                    reference_only=reference_only, historical_cases=unavailable.get("historical_cases", []))
    finally:
        # Ordinary group answers do not persist internal traces or supplement proposals.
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


def _ask_backend(chat_id, question, *, message_id=None):
    token = os.environ.get("FEISHU_GROUP_API_TOKEN")
    if not token:
        raise ValueError("请配置 FEISHU_GROUP_API_TOKEN")
    url = os.environ.get("FEISHU_GROUP_QA_URL", "http://127.0.0.1:8000/api/ask")
    request = Request(url, encode(dict(actor=group_actor(), question=question, feishu_message_id=message_id)).encode(),
                      {"Content-Type": "application/json", "X-Feishu-Group-Id": chat_id,
                       "X-Feishu-Group-Token": token}, method="POST")
    with urlopen(request, timeout=180) as response:
        return json.load(response)["result"]


def select_clarify_project(db, open_id, value, chat_id):
    def toast(message, kind="error"):
        return {"toast": {"type": kind, "content": message}}

    if not isinstance(value, dict) or value.get("action") != "select_clarify_project":
        return toast("无法识别该选择操作。")
    orig_id = value.get("message_id")
    project = value.get("project")
    if (
        not open_id
        or not chat_id
        or chat_id != os.environ.get("FEISHU_GROUP_ID")
        or not isinstance(orig_id, str)
        or not orig_id
        or not isinstance(project, str)
        or not project
    ):
        return toast("这条澄清请求已失效，请重新 @机器人 提问。")
    row = db.execute(
        """SELECT m.chat_id, m.status, t.sender_id, t.topic_id, t.reply_id, t.received_at, t.clarification
           FROM feishu_message_turns t
           JOIN feishu_bot_messages m ON m.message_id = t.message_id
           WHERE t.message_id = ?""",
        (orig_id,),
    ).fetchone()
    if not row or row["chat_id"] != chat_id or row["status"] != "sent":
        return toast("这条澄清请求已失效，请重新 @机器人 提问。")
    if row["sender_id"] != open_id:
        return toast("请由原提问人点击选择，或直接 @机器人 提问。")
    if not row["clarification"]:
        return toast("这条提问已完成选择，请查看最新回复。", "info")
    clarification = json.loads(row["clarification"])
    options = clarification.get("projects") or []
    if project not in options:
        return toast("请选择有效的可选项目。")
    now = time()
    if now - row["received_at"] > CONTINUATION_SECONDS:
        return toast("该提问已超过 15 分钟有效期，请重新 @机器人 提问。")

    h = Harness(db)
    if project not in h.m["spaces"] or project == "team":
        return toast("无效的项目配置。")
    project_name = (clarification.get("project_names") or {}).get(project) or h.m["spaces"][project]["name"]
    synth_id = "cb_" + sha256(f"{orig_id}:{project}:{open_id}".encode()).hexdigest()[:24]
    try:
        with db:
            if db.execute(
                "SELECT 1 FROM feishu_bot_messages WHERE reply_to=? AND status='verified'",
                (orig_id,),
            ).fetchone():
                return toast("已收到您的项目选择，正在查询中…", "info")
            inserted = db.execute(
                """INSERT INTO feishu_bot_messages(message_id,chat_id,question,ready_at,status,reply_to)
                   VALUES(?,?,?,?,'verified',?) ON CONFLICT(message_id) DO NOTHING""",
                (synth_id, chat_id, f"{project_name}项目", now, orig_id),
            ).rowcount == 1
            if inserted:
                db.execute(
                    """INSERT INTO feishu_message_turns(message_id,sender_id,topic_id,parent_id,received_at)
                       VALUES(?,?,?,?,?)""",
                    (synth_id, open_id, row["topic_id"], row["reply_id"] or orig_id, now),
                )
    except sqlite3.OperationalError:
        return toast("系统正忙，请稍后再试。")

    card = {
        "config": {"wide_screen_mode": True, "update_multi": False},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": "项目规则助手 · 已确认范围"}},
        "elements": [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"✅ 已选择 **【{escape_lark_md(project_name)}】**，正在为您核查规则，请稍候…",
                },
            }
        ],
    }
    return {
        "toast": {"type": "success", "content": f"已选择【{project_name}】，正在查询规则…"},
        "card": {"type": "raw", "data": card},
    }


def _card(result, message_id=None):
    def clean(content):
        return INTERNAL_REF.sub("相关条款", content)

    def text(content):
        return {"tag": "plain_text", "content": clean(content)}

    def md(content):
        return {"tag": "lark_md", "content": content}

    def label_time(value):
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M") if "T" in value else value

    clarification = result.get("clarification") if isinstance(result.get("clarification"), dict) else None
    is_help = bool(result.get("help"))
    is_conflict = bool(result.get("ticket"))

    if is_help:
        answer = md(result["answer"])
    else:
        answer_text = clean(result["answer"][:1300])
        safe_answer = escape_lark_md(answer_text)
        if type(result.get("amount")) is int and result.get("unit"):
            amount = rf"(?<!\d){result['amount']}\s*元(?:[/／]{re.escape(result['unit'])})?"
            safe_answer = re.sub(amount, r"**\g<0>**", safe_answer, count=1)
        answer = md(safe_answer)

    elements = []
    if is_help:
        elements.append({"tag": "div", "text": md("👋 **你好！我是团队项目规则助手**")})
    elif is_conflict:
        project_label = escape_lark_md(str(result.get("project") or ""))
        owner_label = escape_lark_md(str(result.get("owner") or "项目负责人"))
        elements.append({
            "tag": "div",
            "text": md(
                f"🔴 **发现同级正式条款冲突，已暂停定案** · 项目「{project_label}」\n"
                f"已自动建单 **#{result['ticket']}**，指派负责人：**{owner_label}**"
            ),
        })
    elif result.get("reference_only"):
        elements.append({"tag": "div", "text": md("📄 **飞书原文快照** · 供查阅")})
    elif result.get("demo"):
        project = f" · {escape_lark_md(result['project'])}" if result.get("project") else ""
        elements.append({"tag": "div", "text": md(f"🧪 **联展演练{project}** · 模拟材料")})
    elif result.get("comparison"):
        elements.append({"tag": "div", "text": md(f"📊 **多项目口径对比** · 查询时点 {label_time(result['as_of'])}")})
    elif clarification:
        project_label = f" · 项目「{escape_lark_md(result['project'])}」" if result.get("project") else ""
        elements.append({"tag": "div", "text": md(f"🔵 **需要补充查询条件**{project_label}")})
    elif result["citations"]:
        source = result["citations"][0]
        window = f"{label_time(source['starts'])} 起"
        if source["ends"]:
            window += f" 至 {label_time(source['ends'])} 前"
        elements.append({
            "tag": "div",
            "text": md(
                f"🟢 **生效中** · 项目「{escape_lark_md(str(result.get('project') or ''))}」"
                f" | 适用时间（北京时间） 自 {window}执行\n查询时点 {label_time(result['as_of'])}"
            ),
        })
    else:
        elements.append({"tag": "div", "text": md("📌 **规则核查结果**")})

    elements.append({"tag": "div", "text": answer})

    if result["citations"]:
        max_len = 400 if result.get("reference_only") else 180
        for item in result["citations"][:4 if result.get("demo") else 3]:
            paragraph = f"第 {item['paragraph']} 段" if item.get("paragraph") else ""
            label = f" · {item['source_label']} {item['source_weight']}/4" if item.get("source_label") else ""
            raw_body = clean(item.get("body") or "")
            trimmed = raw_body[:max_len] + ("…" if len(raw_body) > max_len else "")
            excerpt = "\n" + escape_lark_md(trimmed) if trimmed else ""
            elements.append({
                "tag": "div",
                "text": md(f"📎 **依据来源**：《{escape_lark_md(item['title'])}》{paragraph}{label}{excerpt}"),
            })

    links = {}
    if result.get("conflict_clauses"):
        elements.append({"tag": "hr"})
        for item in result["conflict_clauses"][:4]:
            label = f" · {item['source_label']} {item['source_weight']}/4" if item.get("source_label") else ""
            raw_body = clean(item.get("body") or "")
            trimmed = raw_body[:180] + ("…" if len(raw_body) > 180 else "")
            elements.append({
                "tag": "div",
                "text": md(f"⚖️ **冲突条款**：《{escape_lark_md(item['title'])}》{label}\n{escape_lark_md(trimmed)}"),
            })
            if item.get("url"):
                links[item["url"]] = item["title"]

    extra_cases = result.get("historical_cases", [])
    extra_advisory = result.get("advisory_sources", [])
    extra_pending = result.get("pending", [])
    if extra_cases or extra_advisory or extra_pending:
        elements.append({"tag": "hr"})

    for item in extra_cases:
        elements.append({"tag": "div", "text": md(f"📎 **历史复盘来源**：《{escape_lark_md(item['title'])}》")})
    for item in extra_advisory:
        raw_body = clean(item.get("body") or "")
        trimmed = raw_body[:180] + ("…" if len(raw_body) > 180 else "")
        elements.append({
            "tag": "div",
            "text": md(f"📎 **适用条件参考**：《{escape_lark_md(item['title'])}》\n{escape_lark_md(trimmed)}"),
        })
    for item in [*result["citations"], *extra_cases, *extra_advisory]:
        if item.get("url"):
            links[item["url"]] = item["title"]
    for item in extra_pending:
        raw_pending = clean(item.get("text") or "")
        trimmed = raw_pending[:240] + ("…" if len(raw_pending) > 240 else "")
        elements.append({
            "tag": "div",
            "text": md(
                f"⚠️ **变更预警**：《{escape_lark_md(item['title'])}》待负责人核准，尚未生效\n"
                f"飞书记录的编辑者：{escape_lark_md(item['editor'])}\n{escape_lark_md(trimmed)}"
            ),
        })
        if item.get("url"):
            links[item["url"]] = item["title"]

    notes = []
    if result.get("tool_rounds", 0) > (0 if result.get("demo") else 1):
        notes.append(text(f"🔍 检索轨迹：共 {result['tool_rounds']} 轮 Tool Calling"))
    if clarification and not is_conflict:
        tip = (
            "💡 点击下方按钮即可直接查询对应项目；也可直接回复项目名。"
            if clarification.get("projects")
            else "💡 请直接回复本条消息补充说明，无需重复整句问题。"
        )
        notes.append(text(tip))
    if notes:
        elements.append({"tag": "note", "elements": notes})

    actions = []
    if message_id and clarification and not is_conflict and (projects := clarification.get("projects")):
        project_names = clarification.get("project_names") or {}
        for index, project_id in enumerate(projects):
            label = project_names.get(project_id, project_id)
            actions.append({
                "tag": "button",
                "type": "primary" if index == 0 else "default",
                "text": text(f"查{label}项目"),
                "value": {
                    "action": "select_clarify_project",
                    "message_id": message_id,
                    "project": project_id,
                },
            })
    actions.extend(
        {"tag": "button", "type": "default", "text": text("📄 查看飞书原文"), "url": link}
        for link in links
    )
    if (
        result.get("workspace")
        and not (result.get("demo") or result.get("comparison"))
        and (url := workbench_url(result["workspace"], change=result.get("change_id"), strict=True))
    ):
        actions.append({"tag": "button", "type": "default", "text": text("🔍 查看工作台 Diff 与 Trace"), "url": url})
    if message_id and result.get("feedback"):
        actions.append({
            "tag": "button",
            "type": "default",
            "text": text("🚩 反馈有误"),
            "value": {"action": "open_rule_feedback", "message_id": message_id},
        })
    if actions:
        elements.append({"tag": "action", "actions": actions})

    if is_help:
        template, title = "blue", "项目规则助手 · 使用指南"
    elif is_conflict:
        template, title = "red", "项目规则助手 · 规则冲突待确认"
    elif extra_pending:
        template, title = "orange", "项目规则助手 · 含待核准变更"
    elif clarification:
        template, title = "blue", "项目规则助手 · 请补充查询范围"
    elif result.get("comparison"):
        template, title = "indigo", "项目规则助手 · 多项目口径对比"
    elif result["citations"] and not result.get("reference_only"):
        template, title = "green", "项目规则助手 · 生效口径"
    else:
        template, title = "grey", "项目规则助手"

    return {
        "config": {"wide_screen_mode": True, "update_multi": False},
        "header": {"template": template, "title": text(title)},
        "elements": elements,
    }


def _start_reaction(client, message_id):
    if not message_id.startswith("om_") or not callable(getattr(client, "add_reaction", None)):
        return None
    try:
        reaction_id = client.add_reaction(message_id, "OnIt")
    except FeishuError as exc:
        logging.warning("添加思考中表情失败：%s", exc)
        return None
    return reaction_id if isinstance(reaction_id, str) and reaction_id else None


def _finish_reaction(client, message_id, reaction_id):
    if not message_id.startswith("om_"):
        return
    try:
        if reaction_id and callable(getattr(client, "delete_reaction", None)):
            client.delete_reaction(message_id, reaction_id)
        if reaction_id and callable(getattr(client, "add_reaction", None)):
            client.add_reaction(message_id, "DONE")
    except FeishuError as exc:
        logging.warning("更新完成表情失败：%s", exc)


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
        reply_target = row["reply_to"] or row["message_id"]
        has_turn = db.execute("SELECT 1 FROM feishu_message_turns WHERE message_id=?",
                              (row["message_id"],)).fetchone()
        bridge = {"message_id": row["message_id"]} if has_turn else {}
        reaction_id = _start_reaction(client, reply_target)
        if is_help_command(row["question"]):
            result = _help_result()
        elif is_capture_command(row["question"]):
            from .feishu_capture import capture_discussion
            result = capture_discussion(Harness(db), client, row, group_actor())
        else:
            result = _ask_backend(row["chat_id"], row["question"], **bridge)
        if feedback := result.get("feedback"):
            with db:
                db.execute(
                    """INSERT INTO feishu_answer_context(message_id,ref,shared_source) VALUES(?,?,?)
                       ON CONFLICT(message_id) DO NOTHING""",
                    (row["message_id"], feedback["ref"], feedback["shared_source"]),
                )
        card = _card(result, row["message_id"])
        reply_id = (
            client.reply_card(reply_target, card, row["message_id"])
            if reply_target != row["message_id"]
            else client.reply_card(reply_target, card)
        )
        _finish_reaction(client, reply_target, reaction_id)
        with db:
            db.execute("UPDATE feishu_bot_messages SET status='sent',last_error=NULL WHERE message_id=?",
                       (row["message_id"],))
            if has_turn:
                clarification = result.get("clarification")
                db.execute(
                    """UPDATE feishu_message_turns SET reply_id=?,effective_question=?,clarification=?
                       WHERE message_id=?""",
                    (reply_id if isinstance(reply_id, str) else None, result.get("effective_question", row["question"]),
                     encode(clarification) if clarification else None, row["message_id"]),
                )
                if continued_from := result.get("continued_from"):
                    db.execute("UPDATE feishu_message_turns SET clarification=NULL WHERE message_id=?", (continued_from,))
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
