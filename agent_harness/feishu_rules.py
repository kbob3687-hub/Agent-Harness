"""Turn changed Feishu paragraphs into reviewable, project-scoped rules."""

from datetime import datetime
from hashlib import sha256
import json
import logging
import os
import sqlite3
from time import time

from .feishu import FeishuError, _batch_events, change_target, escape_lark_md, stage_review, workbench_url
from .harness import AMOUNT, Harness, TOPICS, TZ, Trace, UNITS, instant, timestamp, tokens
from .raw_ingest import PENDING
from .review import approve, publish


_CHANGE_SOURCE = """
    FROM feishu_changes c JOIN feishu_batches b ON b.id=c.batch
    JOIN feishu_documents d ON d.id=b.document
"""
_LATEST = """NOT EXISTS (
    SELECT 1 FROM feishu_changes newer JOIN feishu_batches nb ON nb.id=newer.batch
    WHERE nb.document=b.document AND newer.block_id=c.block_id AND newer.id>c.id
)"""
_GENERIC = "feishurule"
_QUERY_FILLER = (
    "今天 现在 当前 最新 请问 多少 能报 怎么 是否 可以 规则 "
    "规定 怎么办 什么 标准 报销 补贴 每场 每人 每日"
)


def _text_key(text):
    return "".join((text or "").split()).strip("。；;")


def _family(db, change):
    prior = db.execute(
        "SELECT r.family " + _CHANGE_SOURCE
        + """ JOIN feishu_rule_reviews r ON c.id=r.change_id
              WHERE b.document=? AND c.block_id=? AND c.id<?
              ORDER BY c.id DESC LIMIT 1""",
        (change["document"], change["block_id"], change["id"]),
    ).fetchone()
    if prior:
        return prior["family"]
    old_text = {_text_key(row["before"]) for row in db.execute(
        "SELECT c.before " + _CHANGE_SOURCE + " WHERE b.document=? AND c.block_id=? AND c.id<=?",
        (change["document"], change["block_id"], change["id"]),
    ) if row["before"]}
    families = {row["family"] for row in db.execute(
        """SELECT c.family,c.body FROM chunks c JOIN docs d ON d.id=c.doc
           WHERE d.space=? AND d.visibility='space_member' AND d.source_type IN ('sop','policy')""",
        (change["space"],),
    ) if _text_key(row["body"]) in old_text}
    if len(families) == 1:
        return families.pop()
    digest = sha256(f'{change["document"]}:{change["block_id"]}'.encode()).hexdigest()
    return _GENERIC + digest[:20].translate(str.maketrans("0123456789", "ghijklmnop"))


def stage_changes(h):
    rows = h.db.execute(
        "SELECT c.*,d.space,d.title,d.id AS document,b.to_revision " + _CHANGE_SOURCE
        + """ WHERE c.kind IN ('added','modified','deleted') AND length(trim(coalesce(c.after,c.before))) BETWEEN 1 AND 2000
              AND NOT EXISTS (SELECT 1 FROM feishu_rule_reviews r WHERE r.change_id=c.id)
              AND """ + _LATEST + " ORDER BY c.id"
    ).fetchall()
    for row in rows:
        owner = next((actor for actor, info in h.m["actors"].items()
                      if row["space"] in info.get("owner", [])), None)
        if owner is None:
            continue
        target = change_target(h, owner, row)
        if row["kind"] == "deleted" and target is None:
            continue
        family = target["family"] if target else _family(h.db, row)
        amounts = {int(amount) for amount in AMOUNT.findall(row["after"] or "")}
        amount = next(iter(amounts)) if family in UNITS and len(amounts) == 1 else None
        with h.db:
            linked = h.db.execute(
                """SELECT candidate FROM feishu_review_sources WHERE change_id=?
                   GROUP BY candidate ORDER BY candidate""", (row["id"],),
            ).fetchall()
            candidate = linked[0]["candidate"] if len(linked) == 1 else stage_review(
                h, owner, row
            )["result"]["candidates"][0]
            h.db.execute(
                """INSERT OR IGNORE INTO feishu_rule_reviews(change_id,candidate,family,amount,unit)
                   VALUES(?,?,?,?,?)""",
                (row["id"], candidate, family, amount, UNITS.get(family) if amount is not None else None),
            )


def _drafts(db, project, filter_sql="", args=()):
    return db.execute(
        """SELECT r.*,c.before,c.after,c.kind,c.batch,c.block_id,b.document,d.title,d.url,d.space,
                  b.to_revision,a.revision,a.state,a.quote,json_extract(a.extraction,'$.target_ref') AS target_ref
           """ + _CHANGE_SOURCE
        + """ JOIN feishu_rule_reviews r ON r.change_id=c.id
              JOIN raw_candidates a ON a.id=r.candidate
              WHERE d.space=? AND a.state IN ('pending','approved') AND """ + _LATEST
        + filter_sql + " ORDER BY c.id DESC",
        (project, *args),
    ).fetchall()


def _terms(question):
    return set(tokens(question)) - set(tokens(_QUERY_FILLER))


def without_topic_aliases(question, family):
    for alias in TOPICS.get(family, ()):
        question = question.replace(alias, " ")
    return question


def _best_match(question, rows, field):
    terms = _terms(question)
    ranked = sorted(
        ((len(terms.intersection(tokens(row[field]))), row) for row in rows),
        key=lambda pair: pair[0], reverse=True,
    )
    if not ranked or ranked[0][0] == 0:
        return []
    return [row for score, row in ranked if score == ranked[0][0]]


def match_published_rule(h, actor, project, snapshot_seq, at, question):
    scope, parameters = h._readable(actor, snapshot_seq, project)
    rows = h.db.execute(
        """SELECT c.ref,c.family,c.body FROM chunks c JOIN docs d ON d.id=c.doc
           JOIN rule_windows w ON w.ref=c.ref """ + scope
        + """ AND d.space=? AND w.starts<=?
              AND (c.family LIKE 'feishurule%' OR (
                c.family NOT IN ('meal','ride','kit','print','receipt') AND EXISTS (
                  SELECT 1 FROM feishu_rule_reviews r JOIN feishu_changes fc ON fc.id=r.change_id
                  JOIN feishu_batches fb ON fb.id=fc.batch JOIN feishu_documents fd ON fd.id=fb.document
                  WHERE r.family=c.family AND fd.space=d.space)))
              AND (w.ends IS NULL OR w.ends>?) AND NOT EXISTS (
                SELECT 1 FROM chunks n JOIN docs nd ON nd.id=n.doc
                JOIN rule_windows nw ON nw.ref=n.ref WHERE nw.replaces=c.ref
                  AND nd.release_seq<=? AND nw.starts<=? AND (nw.ends IS NULL OR nw.ends>?))""",
        (*parameters, project, at, at, snapshot_seq, at, at),
    ).fetchall()
    name = h.m["spaces"][project]["name"]
    return _best_match(question.replace(name, " "), rows, "body")


def pending_rules(db, project, family, question, shared_documents):
    if not shared_documents:
        return []
    documents = tuple(sorted(shared_documents))
    scope = " AND c.kind!='deleted' AND d.id IN (" + ",".join("?" for _ in documents) + ")"
    if family:
        rows = _drafts(db, project, scope + " AND r.family=?", (*documents, family))
        if family in TOPICS:
            related = _drafts(db, project, scope + " AND r.family LIKE 'feishurule%'", documents)
            rows = _best_match(without_topic_aliases(question, family), related, "after") + rows
    else:
        rows = _best_match(question, _drafts(db, project, scope, documents), "after")
    names = json.loads(os.environ.get("FEISHU_OPERATOR_NAMES", "{}"))
    results = []
    for row in rows[:3]:
        _, operators = _batch_events(db, row["batch"], names)
        displays = [operator["display"] for operator in operators]
        # An event can list several editors without attributing individual paragraphs.
        editor = "、".join(dict.fromkeys(displays)) if displays else "编辑者未确认"
        results.append({"text": row["after"], "editor": editor, "title": row["title"],
                        "url": row["url"], "change_id": row["change_id"]})
    return results


def group_sources(h, refs, project):
    sources = {}
    for ref in refs:
        row = h.db.execute("SELECT doc,body FROM chunks WHERE ref=?", (ref,)).fetchone()
        if row is None:
            continue
        origin = h.db.execute(
            "SELECT d.title,d.url " + _CHANGE_SOURCE
            + """ JOIN feishu_review_sources s ON s.change_id=c.id
                  JOIN raw_candidates a ON a.id=s.candidate WHERE a.published_ref=?
                  ORDER BY c.id DESC LIMIT 1""", (ref,),
        ).fetchone()
        if origin is None and project:
            body = _text_key(row["body"])
            bound = h.db.execute(
                """SELECT d.title,d.url,f.body AS text FROM feishu_blocks f
                   JOIN feishu_documents d ON d.id=f.document WHERE d.space=?
                   UNION ALL SELECT d.title,d.url,c.before AS text """ + _CHANGE_SOURCE
                + " WHERE d.space=?", (project, project),
            )
            matches = {(item["title"], item["url"]) for item in bound if _text_key(item["text"]) == body}
            if len(matches) == 1:
                title, url = matches.pop()
                sources[ref] = {"title": title, "url": url}
                continue
        sources[ref] = dict(origin) if origin else {"title": h.doc_title(row["doc"]), "url": None}
    return sources


def _owner_open_ids():
    return json.loads(os.environ.get("FEISHU_ACTOR_OPEN_IDS", "{}"))


def _can_publish(row):
    if row["kind"] == "deleted":
        return bool(row["target_ref"])
    return (row["quote"].strip() == row["after"].strip() and not PENDING.search(row["after"])
            and (row["family"] not in UNITS or row["amount"] is not None))


def approval_card(row, published=False, rejected=False):
    if rejected:
        title, template = "已忽略", "grey"
    elif published:
        title = "已撤回" if row["kind"] == "deleted" else "已生效"
        template = "green"
    else:
        title, template = "规则待核准", "orange"

    before_text = escape_lark_md(str(row["before"] or "新增条款"))
    after_text = escape_lark_md(str(row["after"] or "原文段落已删除"))
    elements = [
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": f"**变更前**\n{before_text}\n\n**变更后**\n{after_text}",
            },
        }
    ]
    if row["target_ref"]:
        prefix = "撤回" if row["kind"] == "deleted" else "替代"
        elements.append({
            "tag": "div",
            "text": {"tag": "lark_md", "content": f"📌 **{prefix}条款**：`{row['target_ref']}`"},
        })

    actions = []
    if not published and not rejected and row["state"] == "pending":
        if _can_publish(row):
            actions.append({
                "tag": "button",
                "type": "primary",
                "text": {"tag": "plain_text", "content": "核准撤回" if row["kind"] == "deleted" else "立即核准生效"},
                "value": {
                    "action": "approve_feishu_rule",
                    "candidate": row["candidate"],
                    "revision": row["revision"],
                },
            })
        else:
            elements.append({
                "tag": "div",
                "text": {"tag": "plain_text", "content": "请在工作台核对正式条款和适用口径。"},
            })
        actions.append({
            "tag": "button",
            "type": "default",
            "text": {"tag": "plain_text", "content": "忽略此次改动"},
            "value": {
                "action": "reject_feishu_rule",
                "candidate": row["candidate"],
                "revision": row["revision"],
            },
        })
        if url := workbench_url(row["space"], candidate=row["candidate"]):
            actions.append({
                "tag": "button",
                "type": "default",
                "text": {"tag": "plain_text", "content": "去工作台设定生效时间"},
                "url": url,
            })
    elif rejected:
        elements.append({
            "tag": "note",
            "elements": [{"tag": "plain_text", "content": "已标记为非规则改动，不改变现行口径且不再触发群内变更预警。"}],
        })

    actions.append({"tag": "button", "text": {"tag": "plain_text", "content": "打开飞书原文"}, "url": row["url"]})
    elements.append({"tag": "action", "actions": actions})
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {"template": template, "title": {"tag": "plain_text", "content": title + " · " + row["title"]}},
        "elements": elements,
    }


def send_due_cards(h, client):
    next_check = None
    identities = _owner_open_ids()
    for actor, data in h.m["actors"].items():
        owner = identities.get(actor)
        if not owner:
            continue
        for project in data.get("owner", []):
            for row in _drafts(h.db, project, " AND r.notified_at IS NULL"):
                if row["ready_at"] > time():
                    next_check = min(next_check or row["ready_at"], row["ready_at"])
                    continue
                key = sha256(f'{row["change_id"]}:{owner}:{row["url"]}'.encode()).hexdigest()[:40]
                try:
                    client.send_review_card(owner, approval_card(row), key)
                except FeishuError as exc:
                    logging.warning("飞书审核卡片发送失败，稍后重试：%s", exc)
                    retry = time() + min(300, 2 ** min(row["attempts"] + 1, 9))
                    with h.db:
                        h.db.execute(
                            """UPDATE feishu_rule_reviews SET attempts=attempts+1,ready_at=?
                               WHERE change_id=? AND notified_at IS NULL""", (retry, row["change_id"]),
                        )
                    next_check = min(next_check or retry, retry)
                else:
                    with h.db:
                        h.db.execute("UPDATE feishu_rule_reviews SET notified_at=? WHERE change_id=?",
                                     (timestamp(), row["change_id"]))
    return max(0, next_check - time()) if next_check is not None else None


def _card_reply(message, kind="error"):
    return {"toast": {"type": kind, "content": message}}


def _resolve_owned_draft(h, db, open_id, candidate):
    draft = db.execute(
        "SELECT space,state,revision FROM raw_candidates WHERE id=?", (candidate,),
    ).fetchone()
    identities = _owner_open_ids()
    actor = next(
        (
            actor_id
            for actor_id, data in h.m["actors"].items()
            if draft and open_id and identities.get(actor_id) == open_id
            and draft["space"] in data.get("owner", [])
        ),
        None,
    )
    return draft, actor


def approve_from_card(db, open_id, value):
    if not isinstance(value, dict) or value.get("action") != "approve_feishu_rule":
        return _card_reply("无法识别该审批操作。")
    candidate, revision = value.get("candidate"), value.get("revision")
    if type(candidate) is not int or type(revision) is not int:
        return _card_reply("卡片缺少审核版本，请打开最新卡片。")
    try:
        h = Harness(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            draft, actor = _resolve_owned_draft(h, db, open_id, candidate)
            if actor is None:
                return _card_reply("只有项目负责人可以核准这条规则。")
            if draft["state"] == "published":
                return _card_reply("这条规则已经发布。", "info")
            rows = _drafts(db, draft["space"], " AND r.candidate=?", (candidate,))
            if not rows or draft["state"] != "pending" or draft["revision"] != revision:
                return _card_reply("文档或审核版本已更新，请打开最新卡片。")
            row = rows[0]
            if db.execute(
                "SELECT 1 FROM feishu_events WHERE document=? AND processed=0 LIMIT 1",
                (row["document"],),
            ).fetchone():
                return _card_reply("该文档还有更新正在同步，请稍后再试。")
            if not _can_publish(row):
                return _card_reply("这条规则需要负责人先核对正文和适用口径。")
            request = {"candidate": candidate, "source": "feishu_card"}
            approved = approve(
                h, Trace(actor, "review_approve", request), actor, candidate, row["family"],
                instant(datetime.now(TZ).isoformat()), rule_text=row["after"],
                amount=row["amount"], unit=row["unit"], replaces=row["target_ref"],
                operation="withdraw" if row["kind"] == "deleted" else "replace" if row["target_ref"] else "parallel",
            )
            publish(h, Trace(actor, "review_publish", request), actor, candidate,
                    approved["result"]["revision"])
        response = _card_reply("条款已撤回。" if row["kind"] == "deleted" else "规则已发布，即刻生效。", "success")
        response["card"] = {"type": "raw", "data": approval_card(row, published=True)}
        return response
    except ValueError as exc:
        return _card_reply(str(exc))
    except sqlite3.OperationalError:
        return _card_reply("审批暂时繁忙，请稍后重试。")


def reject_from_card(db, open_id, value):
    if not isinstance(value, dict) or value.get("action") != "reject_feishu_rule":
        return _card_reply("无法识别该审批操作。")
    candidate, revision = value.get("candidate"), value.get("revision")
    if type(candidate) is not int or type(revision) is not int:
        return _card_reply("卡片缺少审核版本，请打开最新卡片。")
    try:
        h = Harness(db)
        with db:
            db.execute("BEGIN IMMEDIATE")
            draft, actor = _resolve_owned_draft(h, db, open_id, candidate)
            if actor is None:
                return _card_reply("只有项目负责人可以处理这条规则。")
            if draft["state"] == "published":
                return _card_reply("这条规则已经发布，无法忽略。")
            if draft["state"] == "rejected":
                return _card_reply("这条改动已忽略。", "info")
            rows = _drafts(db, draft["space"], " AND r.candidate=?", (candidate,))
            if not rows or draft["state"] != "pending" or draft["revision"] != revision:
                return _card_reply("文档或审核版本已更新，请打开最新卡片。")
            row = rows[0]
            db.execute(
                "UPDATE raw_candidates SET state='rejected', revision=revision+1 WHERE id=?",
                (candidate,),
            )
            Trace(
                actor,
                "feishu_rule_reject",
                {"candidate": candidate, "change_id": row["change_id"], "source": "feishu_card"},
            ).finish(db, status="rejected", candidate=candidate)
        response = _card_reply("已忽略此次文档改动，不改变现行口径。", "success")
        response["card"] = {"type": "raw", "data": approval_card(row, rejected=True)}
        return response
    except ValueError as exc:
        return _card_reply(str(exc))
    except sqlite3.OperationalError:
        return _card_reply("审批暂时繁忙，请稍后重试。")
