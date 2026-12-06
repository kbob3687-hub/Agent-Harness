"""Feishu Docx snapshots, webhook evidence and a durable SQLite queue."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
from time import monotonic, sleep, time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .harness import TZ, encode, instant, tokens
from .rule_text import assignment


EDIT = "drive.file.edit_v1"
COMMENT = "drive.notice.comment_add_v1"
TOKEN = re.compile(r"[a-zA-Z0-9_-]+")
SOURCE_LOOKUP = re.compile(r"^查原文\s*[：:]\s*")


class FeishuError(RuntimeError):
    def __init__(self, message, *, code=None, retryable=False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _at(seconds):
    return instant(datetime.fromtimestamp(seconds, timezone.utc).isoformat())


def escape_lark_md(value):
    return re.sub(r"([\\*_[\]<>])", r"\\\1", value)


def workbench_url(project, *, candidate=None, change=None, strict=False):
    raw = os.environ.get("FEISHU_WORKBENCH_URL", "").strip()
    if not raw:
        return None
    base = urlsplit(raw)
    if base.scheme != "https" or not base.netloc:
        if strict:
            raise ValueError("请配置可在飞书打开的 HTTPS FEISHU_WORKBENCH_URL")
        return None
    params = {"tab": "governance", "workspace": project}
    anchor = ""
    if candidate is not None:
        params["candidate"] = candidate
    if change is not None:
        params["change"] = change
        anchor = f"feishu-change-{change}"
    return urlunsplit((base.scheme, base.netloc, base.path or "/", urlencode(params), anchor))


def document_id(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    parts = parsed.path.strip("/").split("/")
    if (
        parsed.scheme != "https"
        or not (host == "feishu.cn" or host.endswith(".feishu.cn"))
        or parsed.username is not None
        or len(parts) != 2
        or parts[0] != "docx"
        or not TOKEN.fullmatch(parts[1])
    ):
        raise ValueError("请提供飞书新版文档的 https://…/docx/… 链接")
    return parts[1]


class FeishuClient:
    def __init__(self, app_id, app_secret, user_token=None):
        self.app_id, self.app_secret, self.user_token = app_id, app_secret, user_token
        self.token, self.expires = None, 0

    def _request(self, path, *, query=None, method="GET", body=None, token=None):
        url = "https://open.feishu.cn/open-apis" + path
        if query:
            url += "?" + urlencode(query)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(url, encode(body).encode() if body is not None else None,
                      headers, method=method)
        read_only = method == "GET" or path == "/auth/v3/tenant_access_token/internal"
        try:
            return self._read_response(req)
        except FeishuError as exc:
            if not read_only or not exc.retryable:
                raise
            sleep(1)
            return self._read_response(req)

    @staticmethod
    def _read_response(req):
        try:
            with urlopen(req, timeout=10) as response:
                payload = json.load(response)
        except HTTPError as exc:
            code = None
            with exc:
                try:
                    error = json.load(exc)
                except (OSError, ValueError):
                    pass
                else:
                    if isinstance(error, dict) and type(error.get("code")) is int:
                        code = error["code"]
            detail = f"，错误码 {code}" if code is not None else ""
            retryable = exc.code in (408, 429) or 500 <= exc.code < 600 or code == 99991400
            raise FeishuError(f"飞书 API HTTP {exc.code}{detail}", code=code, retryable=retryable) from exc
        except (URLError, OSError, ValueError) as exc:
            raise FeishuError(f"飞书 API 请求失败（{type(exc).__name__}）",
                              retryable=isinstance(exc, OSError)) from exc
        if payload.get("code") != 0:
            code = payload.get("code")
            raise FeishuError(f"飞书 API 错误 {code}: {payload.get('msg')}", code=code,
                              retryable=code == 99991400)
        return payload

    def _token(self, *, as_bot=False):
        if self.user_token and not as_bot:
            return self.user_token
        if not self.app_id or not self.app_secret:
            raise FeishuError("请配置 FEISHU_APP_ID 和 FEISHU_APP_SECRET，或提供 FEISHU_USER_ACCESS_TOKEN")
        if monotonic() >= self.expires:
            data = self._request("/auth/v3/tenant_access_token/internal", method="POST",
                                 body={"app_id": self.app_id, "app_secret": self.app_secret})
            self.token = data["tenant_access_token"]
            self.expires = monotonic() + max(0, data["expire"] - 60)
        return self.token

    def subscribe(self, doc):
        self._request(f"/drive/v1/files/{doc}/subscribe", query={"file_type": "docx"},
                      method="POST", token=self._token())

    def reply_card(self, message_id, card, uuid=None):
        result = self._request(f"/im/v1/messages/{message_id}/reply", method="POST",
                               body={"msg_type": "interactive", "content": encode(card),
                                     "uuid": uuid or message_id},
                               token=self._token(as_bot=True))
        return (result.get("data") or {}).get("message_id")

    def send_review_card(self, owner, card, key):
        self._request("/im/v1/messages", query={"receive_id_type": "open_id"},
                      method="POST", body={"receive_id": owner, "msg_type": "interactive",
                                           "content": encode(card), "uuid": key},
                      token=self._token(as_bot=True))

    def add_reaction(self, message_id, emoji_type="OnIt"):
        result = self._request(
            f"/im/v1/messages/{message_id}/reactions",
            method="POST",
            body={"reaction_type": {"emoji_type": emoji_type}},
            token=self._token(as_bot=True),
        )
        return (result.get("data") or {}).get("reaction_id")

    def delete_reaction(self, message_id, reaction_id):
        self._request(
            f"/im/v1/messages/{message_id}/reactions/{reaction_id}",
            method="DELETE",
            token=self._token(as_bot=True),
        )

    def discussion_messages(self, chat_id, thread_id, received_at):
        query = {"container_id_type": "thread" if thread_id else "chat",
                 "container_id": thread_id or chat_id, "sort_type": "ByCreateTimeDesc", "page_size": 30}
        if not thread_id:
            query.update(start_time=int(received_at) - 15 * 60, end_time=int(received_at) + 1)
        response = self._request("/im/v1/messages", query=query, token=self._token(as_bot=True))
        return response["data"]["items"]

    def folder_files(self, folder):
        query = {"page_size": 200, "folder_token": folder}
        seen = set()
        while True:
            data = self._request("/drive/v1/files", query=query, token=self._token(as_bot=True))["data"]
            yield from data["files"]
            if not data["has_more"]:
                return
            page = data.get("next_page_token")
            if not page or page in seen:
                raise FeishuError("飞书文件夹分页游标无效")
            seen.add(page)
            query["page_token"] = page

    def snapshot(self, doc, since=None):
        token = self._token()
        path = f"/docx/v1/documents/{doc}"
        document = self._request(path, token=token)["data"]["document"]
        observed = _at(time())
        revision = document["revision_id"]
        if type(revision) is not int or revision < 0:
            raise FeishuError("飞书文档版本无效")
        if since is not None and revision <= since:
            return revision, document["title"], observed, None
        query = {"document_revision_id": revision, "page_size": 500}
        page_tokens, blocks = set(), {}
        while True:
            data = self._request(path + "/blocks", query=query, token=token)["data"]
            for block in data["items"]:
                body = _paragraph(block)
                if body is not None:
                    block_id = block["block_id"]
                    if block_id in blocks:
                        raise FeishuError("飞书分页返回重复的段落 ID")
                    blocks[block_id] = body
            if not data["has_more"]:
                return revision, document["title"], observed, blocks
            page = data.get("page_token")
            if not page or page in page_tokens:
                raise FeishuError("飞书文档分页游标无效")
            page_tokens.add(page)
            query["page_token"] = page


def _paragraph(block):
    for key in ("text", "bullet", "ordered", "quote", "todo", "code",
                *(f"heading{i}" for i in range(1, 10))):
        if key in block:
            elements = block[key]["elements"]
            return "".join(_element_text(element) for element in elements)
    return None


def _element_text(element):
    if "text_run" in element:
        return element["text_run"]["content"]
    if "equation" in element:
        return element["equation"]["content"]
    for kind, fields in (
        ("mention_user", ("user_id",)),
        ("mention_doc", ("title", "token")),
        ("reminder", ("expire_time",)),
        ("inline_block", ("block_id",)),
        ("file", ("file_token",)),
        ("link_preview", ("url",)),
        ("undefined", ()),
    ):
        if kind in element:
            data = element[kind]
            value = next((data[field] for field in fields if data.get(field)), "")
            return f"〔{kind}:{value}〕"
    return "〔富文本元素〕"


def bind(h, actor, workspace, url, client):
    if workspace not in h.m["actors"].get(actor, {}).get("owner", []):
        return {"status": "deny"}
    doc = document_id(url)
    row = h.db.execute("SELECT * FROM feishu_documents WHERE id=?", (doc,)).fetchone()
    if row and row["space"] != workspace:
        raise ValueError("该飞书文档已绑定其他项目")
    snapshot = client.snapshot(doc) if row is None else None
    with h.db:
        h.db.execute("BEGIN IMMEDIATE")
        if snapshot is not None:
            revision, title, observed, blocks = snapshot
            if h.db.execute(
                """INSERT INTO feishu_documents VALUES(?,?,?,?,?,?)
                   ON CONFLICT(id) DO NOTHING RETURNING id""",
                (doc, workspace, title, url, revision, observed),
            ).fetchone():
                _save_blocks(h.db, doc, blocks)
        row = h.db.execute("SELECT * FROM feishu_documents WHERE id=?", (doc,)).fetchone()
        if row["space"] != workspace:
            raise ValueError("该飞书文档已绑定其他项目")
        release, count = _index_baseline(h, row)
    result = {"status": "bound", "document": doc, "revision": row["revision"], "title": row["title"],
              "indexed_blocks": count, "index_release": release, "subscribed": True}
    try:
        client.subscribe(doc)
    except FeishuError:
        result["subscribed"] = False
    return result


def _index_baseline(h, document, *, refresh=False):
    db = h.db
    indexed = db.execute(
        """SELECT r.name,d.id,d.source_type,s.revision,
                  (SELECT count(*) FROM chunks c WHERE c.doc=d.id) AS blocks
           FROM feishu_indexed_sources s JOIN docs d ON d.id=s.indexed_doc
           JOIN releases r ON r.seq=d.release_seq WHERE s.document=?""",
        (document["id"],),
    ).fetchone()
    if indexed and (not refresh or indexed["source_type"] != "feishu_baseline"
                    or indexed["revision"] >= document["revision"]):
        return indexed["name"], indexed["blocks"]
    blocks = db.execute(
        "SELECT block_id,position,body FROM feishu_blocks WHERE document=? ORDER BY position,block_id",
        (document["id"],),
    ).fetchall()
    blocks = [block for block in blocks if block["body"].strip()]
    if not blocks:
        return None, 0
    if not db.execute("SELECT 1 FROM releases LIMIT 1").fetchone():
        h.ingest()
    release = f"FS{h._release()['seq'] + 1}"
    seq = db.execute(
        "INSERT INTO releases(name,manifest_sha) VALUES(?,?) RETURNING seq", (release, h.manifest_hash)
    ).fetchone()["seq"]
    digest = hashlib.sha256(encode([tuple(block) for block in blocks]).encode()).hexdigest()
    identity = f'{document["id"]}:{document["revision"]}' if indexed else document["id"]
    ident = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:12], "big")
    indexed_doc = f"F{ident}"
    db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
               (indexed_doc, seq, document["space"], "feishu_baseline", "space_member",
                document["observed_at"][:10], digest))
    db.execute("""INSERT INTO feishu_indexed_sources VALUES(?,?,?,?,?)
                  ON CONFLICT(document) DO UPDATE SET indexed_doc=excluded.indexed_doc,
                  revision=excluded.revision,title=excluded.title,url=excluded.url""",
               (document["id"], indexed_doc, document["revision"], document["title"], document["url"]))
    db.execute("INSERT INTO feishu_source_versions VALUES(?,?,?,?,?)",
               (document["id"], indexed_doc, document["revision"], document["title"], document["url"]))
    if indexed:
        db.execute("""INSERT INTO knowledge_retirements(ref,release_seq,effective_from,reason)
                      SELECT ref,?,?,'source_refresh' FROM chunks WHERE doc=?""",
                   (seq, document["observed_at"], indexed["id"]))
    for block in blocks:
        suffix = hashlib.sha256(block["block_id"].encode()).hexdigest()[:20].translate(
            str.maketrans("0123456789", "ghijklmnop")
        )
        ref = f"{indexed_doc}#{suffix}"
        chunk_id = db.execute(
            "INSERT INTO chunks(ref,doc,family,body) VALUES(?,?,?,?) RETURNING id",
            (ref, indexed_doc, "feishubaseline", block["body"]),
        ).fetchone()["id"]
        db.execute("INSERT INTO search(rowid,tokens) VALUES(?,?)",
                   (chunk_id, " ".join(tokens(document["title"] + " " + block["body"]))))
        db.execute("INSERT INTO rule_windows(ref,starts) VALUES(?,?)", (ref, document["observed_at"]))
    return release, len(blocks)


def classify_baseline(h, actor, document, revision, source_type, effective_from):
    """Record the owner's classification of one verified, already indexed revision."""
    if "://" in document:
        document = document_id(document)
    if source_type not in ("sop", "policy", "minutes", "archived"):
        raise ValueError("无效的飞书来源类型")
    effective = instant(effective_from)
    with h.db:
        h.db.execute("BEGIN IMMEDIATE")
        row = h.db.execute(
            """SELECT f.space,f.revision,s.indexed_doc,s.revision AS indexed_revision,s.title,s.url,
                      d.source_type,d.visibility,d.recorded_on,d.digest,r.name AS release
               FROM feishu_documents f LEFT JOIN feishu_indexed_sources s ON s.document=f.id
               LEFT JOIN docs d ON d.id=s.indexed_doc LEFT JOIN releases r ON r.seq=d.release_seq
               WHERE f.id=?""",
            (document,),
        ).fetchone()
        if row is None:
            raise ValueError("飞书文档尚未绑定")
        if row["space"] not in h.m["actors"].get(actor, {}).get("owner", []):
            return {"status": "deny"}
        if not row["indexed_doc"] or row["indexed_revision"] != revision:
            raise ValueError("指定版本与已入库的飞书快照版本不一致")
        if source_type in ("sop", "policy") and row["revision"] != revision:
            raise ValueError("该快照已发生变更，请按段落核准当前规则")
        blocks = h.db.execute("""SELECT c.*,w.starts AS valid_from FROM chunks c
                                JOIN rule_windows w ON w.ref=c.ref WHERE c.doc=? ORDER BY c.id""",
                              (row["indexed_doc"],)).fetchall()
        if row["source_type"] == source_type and all(b["valid_from"] == effective for b in blocks):
            release = row["release"]
        else:
            release = f"FS{h._release()['seq'] + 1}"
            seq = h.db.execute("INSERT INTO releases(name,manifest_sha) VALUES(?,?)",
                               (release, h.manifest_hash)).lastrowid
            ident = int.from_bytes(hashlib.sha256(f"{document}:{revision}:{seq}".encode()).digest()[:12], "big")
            indexed_doc = f"F{ident}"
            h.db.execute("INSERT INTO docs VALUES(?,?,?,?,?,?,?)", (
                indexed_doc, seq, row["space"], source_type, row["visibility"], row["recorded_on"], row["digest"],
            ))
            h.db.execute("INSERT INTO readers SELECT ?,actor FROM readers WHERE doc=?",
                         (indexed_doc, row["indexed_doc"]))
            h.db.execute("INSERT INTO feishu_source_versions VALUES(?,?,?,?,?)",
                         (document, indexed_doc, revision, row["title"], row["url"]))
            h.db.execute("UPDATE feishu_indexed_sources SET indexed_doc=? WHERE document=?", (indexed_doc, document))
            for block in blocks:
                suffix = block["ref"].split("#", 1)[1]
                ref = f"{indexed_doc}#{suffix}"
                family = block["family"]
                if family == "feishubaseline":
                    pair = assignment(block["body"])
                    family = pair[0] if pair else "feishurule" + suffix
                chunk = h.db.execute("INSERT INTO chunks(ref,doc,family,body,amount,starts) VALUES(?,?,?,?,?,?)",
                                     (ref, indexed_doc, family, block["body"], block["amount"], effective)).lastrowid
                h.db.execute("INSERT INTO search(rowid,tokens) SELECT ?,tokens FROM search WHERE rowid=?",
                             (chunk, block["id"]))
                h.db.execute("INSERT INTO rule_windows(ref,starts) VALUES(?,?)", (ref, effective))
                h.db.execute("INSERT INTO knowledge_retirements VALUES(?,?,?,?,?)",
                             (block["ref"], seq, effective, "reclassify", ref))
    return {"status": "classified", "revision": revision, "source_type": source_type, "release": release}


def _save_blocks(db, doc, blocks):
    db.executemany(
        "INSERT INTO feishu_blocks VALUES(?,?,?,?)",
        ((doc, block_id, i, body) for i, (block_id, body) in enumerate(blocks.items())),
    )


def _ids(value):
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in ("open_id", "union_id", "user_id") if value.get(key)}


def enqueue(db, payload):
    """Persist a verified callback before acknowledging delivery."""
    header = payload["header"]
    kind = header["event_type"]
    if kind not in (EDIT, COMMENT):
        return False
    event = payload["event"]
    comment = None
    if kind == EDIT:
        meta = event
        operators = [ids for value in event.get("operator_id_list") or [] if (ids := _ids(value))]
    else:
        meta = event["notice_meta"]
        operators = [sender] if (sender := _ids(meta.get("from_user_id"))) else []
        comment = {key: event.get(key) for key in ("comment_id", "reply_id", "visibility")}
        comment.update(recipient=_ids(meta.get("to_user_id")), action=meta.get("notice_type"))
    if meta.get("file_type") != "docx":
        return False
    event_id, doc = header["event_id"], meta["file_token"]
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("回调缺少事件 ID")
    created = _at(int(header["create_time"]) / 1000)
    with db:
        return db.execute(
            """INSERT INTO feishu_events(id,document,kind,created_at,operators,comment,processed,ready_at)
               SELECT ?,id,?,?,?,?,?,? FROM feishu_documents WHERE id=?
               ON CONFLICT(id) DO NOTHING""",
            (event_id, kind, created, encode(operators), encode(comment) if comment else None,
             int(kind == COMMENT), time() + 1, doc),
        ).rowcount == 1


def due_in(db):
    value = db.execute("SELECT min(ready_at) FROM feishu_events WHERE processed=0").fetchone()[0]
    return max(0, value - time()) if value is not None else None


def process_next(db, client):
    """Capture one notified document. Returns False when no work is due."""
    now = time()
    target = db.execute(
        "SELECT document FROM feishu_events WHERE processed=0 AND ready_at<=? ORDER BY ready_at LIMIT 1",
        (now,),
    ).fetchone()
    if not target:
        return False
    doc = target["document"]
    events = db.execute(
        "SELECT * FROM feishu_events WHERE document=? AND processed=0 AND ready_at<=?",
        (doc, now),
    ).fetchall()
    previous = db.execute("SELECT * FROM feishu_documents WHERE id=?", (doc,)).fetchone()
    try:
        revision, title, observed, blocks = client.snapshot(doc, previous["revision"])
    except (FeishuError, KeyError, ValueError, TypeError) as exc:
        with db:
            db.executemany(
                """UPDATE feishu_events SET attempts=attempts+1,ready_at=?,last_error=?
                   WHERE id=? AND processed=0""",
                ((time() + min(300, 2 ** min(event["attempts"] + 1, 9)), str(exc), event["id"])
                 for event in events),
            )
        return True
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT revision FROM feishu_documents WHERE id=?", (doc,)).fetchone()[0]
        if current != previous["revision"]:
            return True
        batch = _record_snapshot(db, previous, revision, title, observed, blocks)
        for event in events:
            match = db.execute(
                """SELECT id FROM feishu_batches WHERE document=? AND from_observed<? AND to_observed>=?
                   ORDER BY to_revision LIMIT 1""", (doc, event["created_at"], event["created_at"]),
            ).fetchone()
            older = event["created_at"] <= previous["observed_at"]
            if match or batch or event["attempts"] >= 3 or older:
                related_batch = None if older else batch
                if match:
                    related_batch = match["id"]
                db.execute(
                    """UPDATE feishu_events SET processed=1,batch=?,last_error=NULL
                       WHERE id=? AND processed=0""",
                    (related_batch, event["id"]),
                )
            else:
                db.execute(
                    """UPDATE feishu_events SET attempts=attempts+1,ready_at=?,last_error=NULL
                       WHERE id=? AND processed=0""",
                    (time() + 2 ** (event["attempts"] + 1), event["id"]),
                )
    return True


def _record_snapshot(db, previous, revision, title, observed, blocks):
    if blocks is None or revision <= previous["revision"]:
        return None
    doc = previous["id"]
    old = dict(db.execute(
        "SELECT block_id,body FROM feishu_blocks WHERE document=? ORDER BY position", (doc,)
    ))
    batch = db.execute(
        """INSERT INTO feishu_batches(document,from_revision,to_revision,from_observed,to_observed)
           VALUES(?,?,?,?,?)""", (doc, previous["revision"], revision, previous["observed_at"], observed),
    ).lastrowid
    _save_changes(db, batch, old, blocks)
    db.execute("DELETE FROM feishu_blocks WHERE document=?", (doc,))
    _save_blocks(db, doc, blocks)
    db.execute("UPDATE feishu_documents SET revision=?,title=?,observed_at=? WHERE id=?",
               (revision, title, observed, doc))
    return batch


def _save_changes(db, batch, old, new):
    previous_paragraph = None
    for block in dict.fromkeys([*new, *old]):
        before, after = old.get(block), new.get(block)
        if before != after:
            kind = "added" if before is None else "deleted" if after is None else "modified"
            db.execute(
                "INSERT INTO feishu_changes(batch,block_id,kind,before,after,context) VALUES(?,?,?,?,?,?)",
                (batch, block, kind, before, after, previous_paragraph if after is not None else None),
            )
        if after and after.strip():
            previous_paragraph = after[:400]


def _allowed(h, actor, workspace):
    return workspace in h.m["actors"].get(actor, {}).get("member", [])


def history(h, actor, workspace, start, end, document=None):
    if not _allowed(h, actor, workspace):
        return {"status": "deny", "answer": "当前没有该项目操作权限。"}
    start, end = instant(start), instant(end)
    if start >= end:
        raise ValueError("历史查询的结束时间必须晚于开始时间")
    if document and document.startswith("https://"):
        document = document_id(document)
    parameters = (workspace, document, document, start, end)
    changes = _change_rows(
        h.db,
        """d.space=? AND (? IS NULL OR d.id=?)
           AND EXISTS (SELECT 1 FROM feishu_events e WHERE e.batch=b.id
                       AND e.created_at>=? AND e.created_at<?)""",
        parameters, 101,
    )
    names = json.loads(os.environ.get("FEISHU_OPERATOR_NAMES", "{}"))
    recipients = json.loads(os.environ.get("FEISHU_ACTOR_OPEN_IDS", "{}"))
    results = _change_details(h.db, changes[:100], names)
    comments = []
    recipient = recipients.get(actor)
    if recipient:
        for row in h.db.execute(
            """SELECT e.id,e.document,e.created_at,e.operators,e.comment,d.url,d.title
               FROM feishu_events e JOIN feishu_documents d ON d.id=e.document
               WHERE d.space=? AND (? IS NULL OR d.id=?) AND e.created_at>=? AND e.created_at<?
                 AND e.kind=? AND json_extract(e.comment,'$.recipient.open_id')=?
               ORDER BY e.created_at DESC LIMIT 101""", (*parameters, COMMENT, recipient),
        ):
            entry = dict(row)
            entry["operators"] = _operator_names(json.loads(entry["operators"]), names)
            entry["comment"] = json.loads(entry["comment"])
            comments.append(entry)
    pending = h.db.execute(
        """SELECT count(*) FROM feishu_events e JOIN feishu_documents d ON d.id=e.document
           WHERE d.space=? AND (? IS NULL OR d.id=?) AND e.created_at>=? AND e.created_at<?
             AND e.processed=0""", parameters,
    ).fetchone()[0]
    return dict(status="feishu_history", start=start, end=end, changes=results,
                comments=comments[:100], pending_events=pending,
                truncated=len(changes) > 100 or len(comments) > 100)


def recent_changes(h, actor, workspace, change=None):
    if not _allowed(h, actor, workspace):
        return None
    names = json.loads(os.environ.get("FEISHU_OPERATOR_NAMES", "{}"))
    if change is not None:
        rows = _change_rows(h.db, "d.space=? AND c.id=?", (workspace, change), 1)
        documents = h.db.execute(
            "SELECT id,title,url,revision FROM feishu_documents WHERE id=?", (rows[0]["document"],)
        ).fetchall() if rows else []
        return dict(documents=[dict(row) for row in documents], pending_events=0,
                    changes=_change_details(h.db, rows, names))
    documents = h.db.execute(
        "SELECT id,title,url,revision FROM feishu_documents WHERE space=? ORDER BY title,id",
        (workspace,),
    ).fetchall()
    pending = h.db.execute(
        """SELECT count(*) FROM feishu_events e JOIN feishu_documents d ON d.id=e.document
           WHERE d.space=? AND e.processed=0""",
        (workspace,),
    ).fetchone()[0]
    rows = _change_rows(h.db, "d.space=?", (workspace,), 20)
    return dict(documents=[dict(row) for row in documents], pending_events=pending,
                changes=_change_details(h.db, rows, names))


def _change_rows(db, scope, parameters, limit):
    return db.execute(
        """SELECT c.id,c.block_id,c.kind,c.before,c.after,d.url,d.title,d.id AS document,
                  b.id AS batch,b.from_revision,b.to_revision,b.from_observed,b.to_observed
           FROM feishu_changes c JOIN feishu_batches b ON b.id=c.batch
           JOIN feishu_documents d ON d.id=b.document
           WHERE """ + scope + " ORDER BY b.to_observed DESC,b.id DESC,c.id LIMIT ?",
        (*parameters, limit),
    ).fetchall()


def _change_details(db, rows, names):
    evidence, results = {}, []
    for row in rows:
        change = dict(row)
        batch = change.pop("batch")
        if batch not in evidence:
            evidence[batch] = _batch_events(db, batch, names)
        change["events"], change["operators"] = evidence[batch]
        change["attribution"] = "unconfirmed"
        change["review"] = _review_records(db, change["id"])
        results.append(change)
    return results


def _operator_names(operators, names):
    return [dict(ids, display=next((names[key] for key in ids.values() if key in names),
                                   next(iter(ids.values())))) for ids in operators]


def _batch_events(db, batch, names):
    events, unique = [], {}
    for row in db.execute(
        "SELECT id,created_at,operators FROM feishu_events WHERE batch=? ORDER BY created_at,id", (batch,)
    ):
        operators = _operator_names(json.loads(row["operators"]), names)
        events.append(dict(event_id=row["id"], created_at=row["created_at"], operators=operators))
        for operator in operators:
            key = operator.get("open_id") or operator.get("union_id") or operator.get("user_id")
            unique.setdefault(key, operator)
    return events, list(unique.values())


def _review_records(db, change):
    records = db.execute(
        """SELECT r.id AS candidate,r.state,r.approved_by,r.published_ref,s.published_by,s.published_at,
                  json_extract(r.approval,'$.effective_from') AS effective_from
           FROM feishu_review_sources s JOIN raw_candidates r ON r.id=s.candidate
           WHERE s.change_id=? ORDER BY r.id""", (change,),
    )
    return [dict(row) for row in records]


HISTORY_QUESTION = re.compile(
    r"谁(?:编辑|改)|(?:哪[一几]?(?:段|处|些段落)|什么|哪些)(?:发生)?(?:变更|改动|改了|被改)"
    r"|(?:改了|变更了|修改了)(?:哪|什么)|(?:飞书|文档).{0,12}(?:变更|修改|编辑|评论)(?:历史|记录)"
)


def is_history_question(question):
    return bool(HISTORY_QUESTION.search(question))


def answer_history(h, actor, workspace, question, as_of):
    if workspace is None:
        matches = [key for key, space in h.m["spaces"].items() if space["name"] in question]
        if len(matches) == 1:
            workspace = matches[0]
        else:
            return {"status": "clarify", "answer": "请指定要查询变更历史的项目。"}
    at = datetime.fromisoformat(instant(as_of))
    day = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if "昨天" in question or "昨日" in question:
        day -= timedelta(days=1)
        start, end = day, day + timedelta(days=1)
        if "下午" in question:
            start, end = day.replace(hour=12), day.replace(hour=18)
        elif "上午" in question:
            end = day.replace(hour=12)
    elif "今天" in question or "今日" in question:
        start, end = day, at
    elif "过去24小时" in question or "最近24小时" in question:
        start, end = at - timedelta(days=1), at
    else:
        start, end = at - timedelta(days=7), at
    if end <= start:
        end = start + timedelta(microseconds=1)
    document = None
    if _allowed(h, actor, workspace):
        docs = h.db.execute("SELECT id,title FROM feishu_documents WHERE space=?", (workspace,))
        matches = [row["id"] for row in docs if row["id"] in question or (row["title"] and row["title"] in question)]
        if len(matches) == 1:
            document = matches[0]
        elif "/docx/" in question:
            link = re.search(r"https://[a-zA-Z0-9.-]+/docx/[a-zA-Z0-9_-]+", question)
            if link:
                document = document_id(link.group(0))
    result = history(h, actor, workspace, start.isoformat(), end.isoformat(), document)
    if result["status"] == "deny":
        return result
    lines = []
    for change in result["changes"]:
        actors = "、".join(operator["display"] for operator in change["operators"]) or "飞书未报告操作者"
        before = "（无）" if change["before"] is None else change["before"]
        after = "（无）" if change["after"] is None else change["after"]
        action = {"added": "新增", "deleted": "删除", "modified": "修改"}[change["kind"]]
        lines.append(
            f"《{change['title']}》段落 {change['block_id']}（版本 {change['from_revision']} → "
            f"{change['to_revision']}，{action}）\n修改前：{before}\n修改后：{after}\n"
            f"关联编辑通知的操作者：{actors}。段落修改人和确切修改时间未确认。\n{change['url']}"
        )
    for notice in result["comments"]:
        lines.append(f"《{notice['title']}》于 {notice['created_at']} 收到评论通知 "
                     f"{notice['comment']['comment_id']}。\n{notice['url']}")
    if not lines:
        lines.append("这段时间没有查到飞书段落变更或可见的评论通知。")
    if result["pending_events"]:
        lines.append(f"还有 {result['pending_events']} 条编辑通知待处理。")
    if result["truncated"]:
        lines.append("结果已截断，可缩短时间范围查询。")
    result["answer"] = "\n\n".join(lines)
    return result


def change_for_review(h, actor, change):
    row = h.db.execute(
        """SELECT c.*,d.id AS document,d.space,d.title,b.to_revision
           FROM feishu_changes c JOIN feishu_batches b ON b.id=c.batch
           JOIN feishu_documents d ON d.id=b.document WHERE c.id=?""", (change,),
    ).fetchone()
    if not row or not _allowed(h, actor, row["space"]):
        return None
    return row


def change_target(h, actor, change):
    """Find the exact published paragraph affected by the same upstream block."""
    from .hybrid import _pool
    from .source_authority import SIGNED_SOURCES

    if not change["before"]:
        return None
    at = instant(datetime.now(TZ).isoformat())
    rows, _, _ = _pool(h, actor, h._release(), change["space"], at)
    active = {row["ref"]: row for row in rows if row["space"] == change["space"]
              and row["source_type"] in SIGNED_SOURCES}
    linked = {row["published_ref"] for row in h.db.execute(
        """SELECT a.published_ref FROM raw_candidates a JOIN feishu_review_sources v ON v.candidate=a.id
           JOIN feishu_changes c ON c.id=v.change_id JOIN feishu_batches b ON b.id=c.batch
           WHERE b.document=? AND c.block_id=? AND c.id<?""",
        (change["document"], change["block_id"], change["id"]),
    )}
    suffix = hashlib.sha256(change["block_id"].encode()).hexdigest()[:20].translate(
        str.maketrans("0123456789", "ghijklmnop")
    )
    linked.update(f'{row["indexed_doc"]}#{suffix}' for row in h.db.execute(
        "SELECT indexed_doc FROM feishu_source_versions WHERE document=?", (change["document"],),
    ))
    targets = [active[ref] for ref in linked & active.keys()]
    if not targets and change["kind"] == "modified":
        targets = [row for row in active.values() if row["body"].strip() == change["before"].strip()]
    return targets[0] if len(targets) == 1 else None


def stage_review(h, actor, row, model=None):
    from .harness import Trace
    from .raw_ingest import MAX_FILE_BYTES, WINDOW, _candidate
    from .review import _import_claims

    removed = row["kind"] == "deleted"
    target = change_target(h, actor, row)
    if removed and (target is None or row["space"] not in h.m["actors"].get(actor, {}).get("owner", ())):
        raise ValueError("只有负责人可送审能追溯到已签发条款的删除记录")
    workspace, change, paragraph = row["space"], row["id"], row["before"] if removed else row["after"]
    source = f"{row['title']} ({row['document']})"
    prefix = f"{row['document']}/{row['block_id']}@{row['to_revision']}\n"
    body = prefix + paragraph
    raw = body.encode("utf-8")
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("该段落超过规则接入大小限制")
    digest = hashlib.sha256(raw).hexdigest()
    projects = {workspace: h.m["spaces"][workspace]["name"]}
    if model is None or removed:
        # Manual review preserves the full paragraph for an explicit Owner decision.
        claims = [dict(
            ref=f"raw-{digest[:12]}:{len(prefix)}-{len(body)}",
            start=len(prefix), end=len(body), quote=paragraph, project=workspace,
            speaker=None, signal="withdrawal" if removed else "unclassified", effective_candidate=None,
            review_status="needs_review",
        )]
    else:
        if len(paragraph) > WINDOW:
            raise ValueError("该段落超过单次抽取窗口，请使用手动送审")
        remaining = max(0, WINDOW - len(paragraph) - 2)
        context = (row["context"] or "")[:remaining]
        extracted, _ = model.extract(f"{context}\n\n{paragraph}" if context else paragraph, projects)
        raw_claims = extracted.get("claims") if isinstance(extracted, dict) else None
        if not isinstance(raw_claims, list):
            raise ValueError("抽取未返回有效候选，请重试或手动送审")
        claims = [
            candidate for item in raw_claims[:6]
            if (candidate := _candidate(item, paragraph, len(prefix), projects, digest))
        ]
    if target:
        for claim in claims:
            claim.update(target_ref=target["ref"], suggested_family=target["family"])
    trace = Trace(actor, "feishu_stage", {"workspace": workspace, "change": change})
    with h.db:
        return _import_claims(h, trace, actor, workspace, source, body, digest, claims, change)
