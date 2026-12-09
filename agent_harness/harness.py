"""Scoped knowledge QA and a local subsidy demonstration."""

from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock
from time import perf_counter
from uuid import uuid4

from .embeddings import BgeEmbedder
from .followup import recognize
from . import hybrid
from .rule_text import document_sections
from .subsidy_demo import (
    AMOUNT, LABELS, MENTIONED_AMOUNT, PROPOSAL_LANGUAGE, RECEIPT_EXCEPTION, RECEIPT_EXPENSE,
    RECEIPT_OTHER_EXPENSE, RECEIPT_ROUTINE, REPLACES, SPECIAL_SCOPES, START, TOPICS, UNITS,
    handles as handles_subsidy,
)
from .evidence import validated_conditions
from .source_authority import SIGNED_SOURCES, source_authority

PACKAGE = Path(__file__).resolve().parent
ROOT = PACKAGE.parent
PACK = ROOT / "补贴审批仿真包"
SCHEMA = PACKAGE / "schema.sql"
SCHEMA_VERSION = 1
_WAL_LOCK = Lock()
TZ = timezone(timedelta(hours=8))
ENGINE = "extractive-v1"
COMPARE_INTENT = re.compile(
    r"对比|比较|区别|差异|分别|各自|哪个(?:更)?[高低多少快慢]|哪边|哪家|两[个家边]|都(?:是|按|怎么|要)"
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha(data):
    return hashlib.sha256(data).hexdigest()


@lru_cache
def build_hash():
    return sha(
        b"".join(
            (PACKAGE / name).read_bytes()
            for name in (
                "harness.py",
                "schema.sql",
                "model_client.py",
                "followup.py",
                "cli.py",
                "hybrid.py",
                "evidence.py",
                "rule_text.py",
                "subsidy_demo.py",
                "offline.py",
                "raw_ingest.py",
                "embeddings.py",
                "grounded_model.py",
                "tool_agent.py",
                "review.py",
                "feishu.py",
                "feishu_rules.py",
                "feishu_feedback.py",
                "feishu_webhook.py",
            )
        )
    )


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def tokens(text):
    words = re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.lower())
    return sorted(
        {
            term
            for word in words
            for term in (
                [word]
                if word.isascii() or len(word) == 1
                else [word[i : i + 2] for i in range(len(word) - 1)]
            )
        }
    )


def instant(text):
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError("业务时点必须带时区，例如 2026-11-19T00:00:00+08:00")
    return moment.astimezone(TZ).isoformat(timespec="microseconds")


class _PendingWrites:
    def __init__(self, db, persist):
        self.db = db
        self.persist = persist
        self.nested = None

    def begin(self):
        if self.nested is None:
            nested = self.db.in_transaction
            self.db.execute("SAVEPOINT harness_write" if nested else "BEGIN IMMEDIATE")
            self.nested = nested


@contextmanager
def write_transaction(db, *, deferred=False, persist=True):
    """Own just this operation's writes, optionally starting at the first audit or ticket."""
    writes = _PendingWrites(db, persist)
    if not deferred:
        writes.begin()
    committed = False
    try:
        yield writes
        if writes.nested is not None and writes.persist:
            db.execute("RELEASE harness_write" if writes.nested else "COMMIT")
            committed = True
    finally:
        if writes.nested is not None and not committed and db.in_transaction:
            if writes.nested:
                db.execute("ROLLBACK TO harness_write")
                db.execute("RELEASE harness_write")
            else:
                db.execute("ROLLBACK")


class Trace:
    def __init__(self, actor, operation, request, *, on_event=None, writes=None):
        self.start = perf_counter()
        self.on_event = on_event
        self._writes = writes
        self.data = dict(
            run_id=uuid4().hex,
            started_at=timestamp(),
            actor=actor,
            operation=operation,
            request=request,
            engine=ENGINE,
            build_sha256=build_hash(),
            model_calls=0,
            events=[],
        )

    def log(self, step, **values):
        event = dict(
            step=step,
            elapsed_ms=round((perf_counter() - self.start) * 1000, 3),
            **values,
        )
        self.data["events"].append(event)
        if self.on_event is not None:
            self.on_event(event)

    def begin_write(self):
        # A managed online ask opens one transaction at its first audit or ticket write.
        if self._writes is not None:
            self._writes.begin()

    def finish(self, db, **result):
        self.log("finish", status=result["status"])
        self.data["result"] = result
        self.begin_write()
        db.execute(
            "INSERT INTO runs VALUES(?,?,?,?)",
            (
                self.data["run_id"],
                self.data["actor"],
                self.data["operation"],
                encode(self.data),
            ),
        )
        return self.data


def _file_version(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns


@lru_cache(maxsize=16)
def _pack_metadata(manifest_version, media_version, project_versions):
    raw = manifest_version[0].read_bytes()
    manifest = json.loads(raw)
    base_hash = manifest_hash = sha(raw)
    media_ids = []
    if media_version:
        media_raw = media_version[0].read_bytes()
        media = json.loads(media_raw)
        media_ids = [doc["id"] for doc in media]
        base_ids = {doc["id"] for doc in manifest["documents"]}
        if (len(set(media_ids)) != len(media_ids) or base_ids.intersection(media_ids)
                or any(doc["release"] != "R0" or doc["source_type"] not in ("minutes", "chat", "case")
                       for doc in media)):
            raise ValueError("多信源清单只能向 R0 追加独立的参考材料")
        manifest["documents"].extend(media)
        manifest["releases"]["R0"]["documents"].extend(media_ids)
        manifest_hash = sha(raw + b"\x00" + media_raw)
    for path, *_ in project_versions:
        projects = json.loads(path.read_text("utf-8-sig"))
        manifest["spaces"].update(projects.get("spaces", {}))
        manifest["actors"].update(projects.get("actors", {}))
        for actor, spaces in projects.get("memberships", {}).items():
            members = manifest["actors"][actor]["member"]
            members[:] = list(dict.fromkeys([*members, *spaces]))
        for role in manifest["actors"].values():
            named = set(role.get("member", ())) | set(role.get("owner", ()))
            if named - manifest["spaces"].keys():
                raise ValueError(f"项目配置中的成员或负责人引用了未注册的项目：{path}")
    return manifest, manifest_hash, base_hash, media_ids


class Harness:
    def __init__(self, db, pack=None, model=None, embedder=None):
        pack = Path(pack or os.environ.get("AGENT_HARNESS_PACK") or PACK)
        self.db, self.pack = db, pack
        self.model = model
        self.embedder = embedder
        config = pack.resolve() / "config"
        media = config / "source_media.json"
        projects = config / "feishu_projects.json"
        project_versions = [_file_version(projects)] if projects.is_file() else []
        if pack == PACK and (site_projects := os.getenv("AGENT_HARNESS_PROJECT_CONFIG")):
            project_versions.append(_file_version(Path(site_projects).resolve()))
        manifest, self.manifest_hash, base_hash, media_ids = _pack_metadata(
            _file_version(config / "manifest.json"), _file_version(media) if media.is_file() else None,
            tuple(project_versions),
        )
        self.m = deepcopy(manifest)
        self.subsidy_demo = pack.resolve() == PACK or self.m.get("demo_adapter") == "subsidy"
        self.known_manifest_hashes = {self.manifest_hash, base_hash}
        self.docs = {doc["id"]: doc for doc in self.m["documents"]}
        self._initialize_database()
        if media_ids:
            self._add_media_sources(base_hash, media_ids)

    def _initialize_database(self):
        db = self.db
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        needs_migration = db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION
        if db.in_transaction:
            # SQLite silently ignores attempts to enable foreign keys inside a transaction.
            if not db.execute("PRAGMA foreign_keys").fetchone()[0]:
                raise sqlite3.OperationalError("Enable foreign_keys before starting a Harness transaction")
            if needs_migration:
                raise sqlite3.OperationalError("Initialize the Harness schema before starting a transaction")
        else:
            db.execute("PRAGMA foreign_keys=ON")
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            if mode != "wal" and db.execute("PRAGMA database_list").fetchone()["file"]:
                with _WAL_LOCK:
                    db.execute("PRAGMA journal_mode=WAL").fetchone()
            db.execute("PRAGMA synchronous=NORMAL")
            if (db.execute("PRAGMA temp_store").fetchone()[0] != 2
                    and not db.execute("SELECT 1 FROM sqlite_temp_master LIMIT 1").fetchone()):
                db.execute("PRAGMA temp_store=MEMORY")
        if needs_migration:
            # executescript can implicitly commit a preceding BEGIN in legacy mode.
            # Keep BEGIN inside the script and finish it explicitly in every mode.
            try:
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA.read_text("utf-8"))
                self._migrate_tickets()
                self._migrate_feishu_tables()
                if self.subsidy_demo:
                    self._backfill_print_limits()
                hybrid.index_windows(db, TZ, instant)
                db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _add_media_sources(self, base_hash, media_ids):
        """Add the sample references to a database built from this exact base manifest."""
        exists = """SELECT seq FROM releases WHERE name='R0' AND manifest_sha=?
                    AND NOT EXISTS (SELECT 1 FROM releases WHERE manifest_sha=?)"""
        hashes = (base_hash, self.manifest_hash)
        if not self.db.execute(exists, hashes).fetchone():
            return
        with write_transaction(self.db):
            if not self.db.execute(exists, hashes).fetchone():
                return
            seq = self.db.execute("SELECT max(seq) FROM releases").fetchone()[0] + 1
            release = f"M{seq}"
            trace = Trace("local_admin", "ingest", {"release": release, "reason": "source_media"})
            self.db.execute("INSERT INTO releases VALUES(?,?,?)", (seq, release, self.manifest_hash))
            self._load_documents("R0", seq, media_ids, trace)
            trace.finish(self.db, status="indexed", release=release, documents=media_ids)

    def review_import(self, actor, workspace, source, artifact):
        from .review import import_artifact

        trace = Trace(actor, "review_import", {"workspace": workspace, "source": source.name})
        return import_artifact(self, trace, actor, workspace, source, artifact)

    def review_list(self, actor, workspace=None):
        from .review import list_candidates

        return list_candidates(self, Trace(actor, "review_list", {"workspace": workspace}), actor, workspace)

    def review_approve(self, actor, candidate, **fields):
        from .review import approve

        return approve(self, Trace(actor, "review_approve", {"candidate": candidate}), actor, candidate, **fields)

    def review_publish(self, actor, candidate, revision):
        from .review import publish

        trace = Trace(actor, "review_publish", {"candidate": candidate, "revision": revision})
        return publish(self, trace, actor, candidate, revision)

    def review_rollback(self, actor, candidate, effective_from=None):
        from .review import rollback

        trace = Trace(actor, "review_rollback", {"candidate": candidate, "effective_from": effective_from})
        return rollback(self, trace, actor, candidate, effective_from=effective_from)

    def feishu_history(self, actor, workspace, start, end, document=None):
        from .feishu import history

        trace = Trace(actor, "feishu_history", dict(workspace=workspace, start=start, end=end, document=document))
        return trace.finish(self.db, **history(self, actor, workspace, start, end, document))

    def doc_title(self, doc):
        return self.doc_titles([doc])[doc]

    def doc_titles(self, doc_ids):
        titles = {doc: self.docs[doc]["title"] if doc in self.docs else doc
                  for doc in doc_ids}
        remaining = [doc for doc in titles if doc not in self.docs]
        if remaining:
            rows = self.db.execute(
                """SELECT ids.value, coalesce(f.title, '回退恢复 · ' || rb.source,
                       (SELECT r.source FROM chunks c JOIN raw_candidates r ON r.published_ref=c.ref
                        WHERE c.doc=ids.value ORDER BY c.id LIMIT 1), ids.value)
                   FROM json_each(?) ids
                   LEFT JOIN feishu_source_versions f ON f.indexed_doc=ids.value
                   LEFT JOIN raw_candidates rb ON ids.value GLOB 'RB[0-9]*'
                     AND substr(ids.value,3) NOT GLOB '*[^0-9]*'
                     AND rb.id=CAST(substr(ids.value,3) AS INTEGER)""",
                (encode(remaining),),
            )
            titles.update(rows)
        return titles

    def _migrate_tickets(self):
        if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='open_ticket_by_kind'"
        ).fetchone():
            return
        if not any(
            row["name"] == "kind"
            for row in self.db.execute("PRAGMA table_info(tickets)")
        ):
            self.db.execute(
                "ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'change_request'"
            )
        self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS open_ticket_by_kind
            ON tickets(space,family,kind,proposal) WHERE status='open'""")
        self.db.execute("DROP INDEX IF EXISTS open_proposal")

    def _migrate_feishu_tables(self):
        bot_cols = {
            row["name"] for row in self.db.execute("PRAGMA table_info(feishu_bot_messages)")
        }
        fb_cols = {
            row["name"] for row in self.db.execute("PRAGMA table_info(feishu_feedback)")
        }
        statements = []
        if "reply_to" not in bot_cols:
            statements.append("ALTER TABLE feishu_bot_messages ADD COLUMN reply_to TEXT")
        for col, sql in (
            ("owner_notified_at", "ALTER TABLE feishu_feedback ADD COLUMN owner_notified_at TEXT"),
            ("owner_notify_after", "ALTER TABLE feishu_feedback ADD COLUMN owner_notify_after REAL NOT NULL DEFAULT 0"),
            ("owner_attempts", "ALTER TABLE feishu_feedback ADD COLUMN owner_attempts INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in fb_cols:
                statements.append(sql)
        for sql in statements:
            self.db.execute(sql)

    def _release(self, name=None):
        row = (
            self.db.execute("SELECT * FROM releases WHERE name=?", (name,))
            if name
            else self.db.execute("SELECT * FROM releases ORDER BY seq DESC LIMIT 1")
        ).fetchone()
        if not row:
            raise ValueError("快照尚未接入，请检查 release 或先运行 ingest")
        if row["manifest_sha"] not in self.known_manifest_hashes:
            raise ValueError("接入清单已变化，请在新数据库重建快照")
        return row

    def _signed_amount(self, ref, family, space, recorded_on, body):
        amounts = AMOUNT.findall(body)
        if len(amounts) != 1:
            raise ValueError(f"{ref} 无法唯一提取额度")
        starts = recorded_on + "T00:00:00+08:00"
        match = REPLACES.search(body)
        replaces = match[1] if match else None
        date = START.search(body)
        if date:
            m, day, h, minute = map(int, date.groups())
            starts = datetime(
                int(recorded_on[:4]), m, day, h, minute, tzinfo=TZ
            ).isoformat()
        elif replaces:
            raise ValueError(f"{ref} 缺少可解析的生效时刻")
        if replaces:
            parent = self.db.execute(
                "SELECT c.family,d.space FROM chunks c JOIN docs d ON d.id=c.doc WHERE c.ref=?",
                (replaces,),
            ).fetchone()
            if not parent or (parent["family"], parent["space"]) != (family, space):
                raise ValueError(f"{ref} 替代链无效")
        return int(amounts[0]), instant(starts), replaces

    def _backfill_print_limits(self):
        rows = self.db.execute(
            """SELECT c.ref,c.body,d.space,d.recorded_on
               FROM chunks c JOIN docs d ON c.doc=d.id JOIN releases r ON r.seq=d.release_seq
               WHERE c.family='print' AND c.amount IS NULL AND d.source_type='sop'
               AND r.manifest_sha=? AND d.id IN (SELECT value FROM json_each(?)) ORDER BY c.id""",
            (self.manifest_hash, encode(list(self.docs))),
        ).fetchall()
        for row in rows:
            fields = self._signed_amount(
                row["ref"],
                "print",
                row["space"],
                row["recorded_on"],
                row["body"],
            )
            self.db.execute(
                "UPDATE chunks SET amount=?,starts=?,replaces=? WHERE ref=?",
                (*fields, row["ref"]),
            )

    def _load(self, name, ids, trace):
        self.db.execute(
            "INSERT INTO releases(name,manifest_sha) VALUES(?,?)",
            (name, self.manifest_hash),
        )
        seq = self._release(name)["seq"]
        self._load_documents(name, seq, ids, trace)

    def _load_documents(self, name, seq, ids, trace):
        replacements = []
        for doc_id in ids:
            d = self.docs[doc_id]
            if d["release"] != name:
                raise ValueError("文件与快照不一致")
            raw = (self.pack / d["path"]).read_bytes()
            digest = sha(raw)
            self.db.execute(
                "INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
                (
                    doc_id,
                    seq,
                    d["space"],
                    d["source_type"],
                    d["visibility"],
                    d["recorded_on"],
                    digest,
                ),
            )
            self.db.executemany(
                "INSERT INTO readers VALUES(?,?)",
                [(doc_id, a) for a in d.get("allowed_users", [])],
            )
            refs = []
            for ref, family, title, body in document_sections(raw.decode("utf-8-sig"), d):
                amount = starts = replaces = None
                if self.subsidy_demo and family in TOPICS and d["source_type"] == "sop":
                    amount, starts, replaces = self._signed_amount(
                        ref, family, d["space"], d["recorded_on"], body
                    )
                if d.get("effective_from"):
                    starts = hybrid.effective_instant(d["effective_from"], instant)
                if d.get("replaces"):
                    if d["source_type"] not in SIGNED_SOURCES:
                        raise ValueError(f"{doc_id} 的来源类型不能替代正式规则")
                    replacements.append((ref, d["space"], family, d["replaces"]))
                row = self.db.execute(
                    "INSERT INTO chunks(ref,doc,family,body,amount,starts,replaces) VALUES(?,?,?,?,?,?,?)",
                    (ref, doc_id, family, body, amount, starts, replaces),
                )
                self.db.execute(
                    "INSERT INTO search(rowid,tokens) VALUES(?,?)",
                    (row.lastrowid, " ".join(tokens(title + " " + body))),
                )
                if conditions := d.get("conditions", {}).get(ref):
                    self.db.execute("INSERT INTO clause_conditions VALUES(?,?)",
                                    (ref, validated_conditions(conditions, body)))
                refs.append(ref)
            if not refs:
                raise ValueError(f"{doc_id} 缺少条款正文")
            trace.log("index_document", doc=doc_id, sha256=digest, anchors=refs)
        for ref, space, family, target in replacements:
            parents = self.db.execute(
                """SELECT c.ref FROM chunks c JOIN docs d ON c.doc=d.id
                   WHERE d.space=? AND c.family=? AND (c.ref=? OR c.doc=?) AND c.ref!=?
                     AND d.source_type IN ('sop','policy')""", (space, family, target, target, ref)
            ).fetchall()
            if len(parents) != 1:
                raise ValueError(f"{ref} 的替代目标不唯一或不适用")
            self.db.execute("UPDATE chunks SET replaces=? WHERE ref=?", (parents[0]["ref"], ref))
        hybrid.index_windows(self.db, TZ, instant)
        for ref, _, _, _ in replacements:
            seen = {ref}
            window = self.db.execute("SELECT starts,replaces FROM rule_windows WHERE ref=?", (ref,)).fetchone()
            while parent := window["replaces"]:
                if parent in seen:
                    raise ValueError(f"{ref} 的替代链存在循环")
                seen.add(parent)
                previous = self.db.execute("SELECT starts,replaces FROM rule_windows WHERE ref=?", (parent,)).fetchone()
                if previous is None or previous["starts"] > window["starts"]:
                    raise ValueError(f"{ref} 的替代链缺少已生效的前序条款")
                window = previous

    def ingest(self):
        tr = Trace("local_admin", "ingest", {"release": "R0"})
        if self.db.execute("SELECT 1 FROM releases WHERE name='R0'").fetchone():
            self._release("R0")
            for row in self.db.execute(
                "SELECT id,digest FROM docs WHERE release_seq=(SELECT seq FROM releases WHERE name='R0')"
            ):
                if (
                    sha((self.pack / self.docs[row["id"]]["path"]).read_bytes())
                    != row["digest"]
                ):
                    raise ValueError("快照文件发生变化，请使用新版本")
            tr.log("already_indexed", release="R0")
        else:
            self._load("R0", self.m["releases"]["R0"]["documents"], tr)
        count = self.db.execute(
            "SELECT COUNT(*) FROM chunks JOIN docs ON doc=docs.id WHERE release_seq=(SELECT seq FROM releases WHERE name='R0')"
        ).fetchone()[0]
        return tr.finish(self.db, status="indexed", release="R0", chunks=count)

    def _scope(self, actor, workspace, question, prior_project=None):
        member = self.m["actors"].get(actor, {}).get("member", [])
        names = {s: v["name"] for s, v in self.m["spaces"].items() if s != "team"}
        mentions = [s for s, n in names.items() if n in question]
        focus = [
            s
            for s in mentions
            if re.search(
                r"(?:只问|只看|仅问|换到|切到|改查|这次(?:是|问|查)?|本次(?:是|问|查)?)\s*"
                + re.escape(names[s]),
                question,
            )
        ]
        if len(focus) == 1:
            mentions = focus
        if (
            any(s not in member for s in mentions)
            or (workspace and workspace not in member)
            or not member
        ):
            return None, "deny"
        if len(mentions) > 1:
            return None, "clarify"
        project = mentions[0] if mentions else prior_project or workspace
        if project and project not in member:
            return None, "deny"
        if not project:
            projects = [s for s in member if s in names]
            project = projects[0] if len(projects) == 1 else None
        return (project, "ok") if project in names else (None, "clarify")

    def _scope_projects(self, actor, workspace, question, prior_project=None):
        """Resolve one target project or multiple projects for an explicit comparison."""
        member = self.m["actors"].get(actor, {}).get("member", [])
        names = {s: v["name"] for s, v in self.m["spaces"].items() if s != "team"}
        mentions = [s for s, n in names.items() if n in question]
        focus = [
            s
            for s in mentions
            if re.search(
                r"(?:只问|只看|仅问|换到|切到|改查|这次(?:是|问|查)?|本次(?:是|问|查)?)\s*"
                + re.escape(names[s]),
                question,
            )
        ]
        if len(focus) == 1:
            mentions = focus
        if (
            any(s not in member for s in mentions)
            or (workspace and workspace not in member)
            or not member
        ):
            return [], "deny"
        if len(mentions) > 1 and COMPARE_INTENT.search(question):
            return mentions, "compare"
        project, status = self._scope(actor, workspace, question, prior_project)
        if status == "ok":
            return [project], "ok"
        return [], status

    def _readable(self, actor, release_seq, project=None, *, group_refs=None):
        spaces = self.m["actors"].get(actor, {}).get("member", [])
        if project is not None:
            spaces = [space for space in spaces if space in (project, "team")] if project in spaces else []
        placeholders = ",".join("?" for _ in spaces) or "NULL"
        clause = f""" WHERE d.release_seq<=? AND d.space IN ({placeholders})
                   AND (d.visibility='space_member' OR EXISTS
                     (SELECT 1 FROM readers r WHERE r.doc=d.id AND r.actor=?)) """
        params = (release_seq, *spaces, actor)
        if group_refs is not None:
            # JSON keeps large shared collections within SQLite's parameter limit.
            clause += " AND d.visibility='space_member' AND c.ref IN (SELECT value FROM json_each(?))"
            params += (encode(list(group_refs)),)
        return clause, params

    @contextmanager
    def _read_snapshot(self):
        """Read every project's candidates at one commit, preserving caller transactions."""
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")

    def _rank(self, query, clause, params, limit=10, *, candidate_refs=None):
        expression = " OR ".join('"' + term + '"' for term in tokens(query))
        if not expression:
            return []
        if candidate_refs is not None:
            # A grant between retrieval channels must not expand this request's candidate set.
            clause += " AND c.ref IN (SELECT value FROM json_each(?))"
            params = (*params, encode(list(candidate_refs)))
        return self.db.execute(
            """SELECT c.ref,c.body,d.space,d.source_type,d.recorded_on,bm25(search) AS score
               FROM search JOIN chunks c ON c.id=search.rowid JOIN docs d ON c.doc=d.id"""
            + clause
            + " AND search MATCH ? ORDER BY score,c.ref LIMIT ?",
            (*params, expression, limit),
        ).fetchall()

    def _evidence(self, row):
        evidence = {
            key: row[key]
            for key in ("ref", "space", "source_type", "recorded_on", "body")
        }
        return {**evidence, **source_authority(row["source_type"])}

    def _source_lookup(self, trace, actor, workspace, snap, term, group_refs):
        project, scope_status = self._scope(actor, workspace, term)
        trace.log("scope", decision=scope_status, project=project)
        if scope_status != "ok":
            message = "当前无访问权限。" if scope_status == "deny" else "请指定要查询的项目。"
            return trace.finish(self.db, status=scope_status, answer=message, citations=[])
        scope, params = self._readable(actor, snap["seq"], project, group_refs=group_refs)
        scope += " AND EXISTS (SELECT 1 FROM feishu_source_versions s WHERE s.indexed_doc=d.id)"
        scope += " AND d.source_type!='archived'"
        scope += " AND NOT EXISTS (SELECT 1 FROM knowledge_retirements k WHERE k.ref=c.ref AND k.release_seq<=? AND k.effective_from<=?)"
        params += (snap["seq"], trace.data["request"]["as_of"])
        rows = self._rank(term, scope, params)[:3]
        trace.log("feishu_baseline_lookup", evidence_ids=[row["ref"] for row in rows])
        if not rows:
            return trace.finish(self.db, status="need_evidence", space=project, citations=[],
                                answer="没有找到匹配的飞书原文，请补充文档名或关键词。")
        return trace.finish(self.db, status="answer", space=project, reference_only=True,
                            citations=[row["ref"] for row in rows],
                            answer="飞书原文摘录\n" + "\n\n".join(row["body"][:400] for row in rows))

    def _answer_receipt(self, trace, answer, actor, project, release_seq, at, question, rows=None):
        family = "receipt"
        trace.log("intent", matched_families=[family])
        if not RECEIPT_EXPENSE.search(question) or RECEIPT_OTHER_EXPENSE.search(question):
            return answer(
                "clarify", "目前的电子回执条款适用于餐费和交通费。请确认要查询的费用类型。",
                family=family,
            )
        if rows is None:
            clause, params = self._readable(actor, release_seq, project)
            rows = self.db.execute(
                "SELECT c.ref,c.body,d.space,d.source_type,d.recorded_on,d.digest "
                "FROM chunks c JOIN docs d ON c.doc=d.id"
                + clause + " AND c.family=? ORDER BY c.ref",
                (*params, family),
            ).fetchall()
        else:
            rows = [row for row in rows if row["family"] == family]
        trace.log(
            "retrieve", family=family, method="family_lookup",
            candidates=[dict(ref=row["ref"], space=row["space"]) for row in rows],
        )
        signed = []
        for row in rows:
            effective = row["source_type"] == "sop" and row["recorded_on"] <= at[:10]
            trace.log(
                "rule_check", ref=row["ref"], source_type=row["source_type"],
                valid_from=row["recorded_on"],
                decision="applicable_procedure" if effective else "unsigned_or_future",
            )
            if effective:
                signed.append(row)
        if len(signed) != 1 or signed[0]["space"] != "team":
            return answer(
                "need_evidence", "该时点缺少可唯一确认的团队通用电子回执条款。",
                family=family,
            )
        if RECEIPT_EXCEPTION.search(question):
            ticket, owner, decision = self._ticket(
                trace, project, family, "supplement", "核实回执缺失时的补交或替代凭证要求"
            )
            trace.log(
                "supplement_ticket", ticket=ticket, owner=owner, decision=decision,
                evidence_ids=[], routine_procedure_ref=signed[0]["ref"],
            )
            return answer(
                "need_evidence", f"现有条款只说明正常提交方式。缺少确认回执异常如何处理的依据，已交给{owner}补证。",
                family=family, ticket=ticket, owner=owner,
            )
        if not RECEIPT_ROUTINE.search(question):
            return answer(
                "clarify", "你想查电子回执的上传位置、是否需要纸本，还是提交后要保留什么？",
                family=family,
            )
        row = signed[0]
        trace.log(
            "evidence", ref=row["ref"], source_sha256=row["digest"], quote=row["body"]
        )
        return answer("answer", row["body"], [row["ref"]], family=family)

    def _advisory_amounts(self, trace, question, rows, project, family, as_of, value):
        amounts = {int(item) for item in MENTIONED_AMOUNT.findall(question)} - {value}
        if not amounts:
            return []
        advisory = []
        for row in sorted(rows, key=lambda item: -source_authority(item["source_type"])["source_weight"]):
            kind = row["source_type"]
            if (
                row["space"] != project
                or kind not in ("chat", "minutes", "case")
                or row["recorded_on"] > as_of[:10]
                or (kind != "case" and not PROPOSAL_LANGUAGE.search(row["body"]))
            ):
                continue
            matches = sorted(
                amounts & {int(item) for item in MENTIONED_AMOUNT.findall(row["body"])}
            )
            if matches:
                advisory.append((row["ref"], matches, kind))
                trace.log(
                    "advisory_evidence",
                    ref=row["ref"],
                    source_sha256=row["digest"],
                    quote=row["body"],
                    amounts=matches,
                    authority="historical_case" if kind == "case" else "proposal",
                    family=family,
                    source_type=kind,
                    **source_authority(kind),
                )
        return advisory

    def _prior_intent(self, actor, run_id, mode):
        row = self.db.execute(
            "SELECT data FROM runs WHERE id=? AND actor=? AND operation='ask'",
            (run_id, actor),
        ).fetchone()
        if row:
            run = json.loads(row["data"])
            request = run["request"]
            intent = run.get("continuation")
            previous_mode = request.get("mode", "template")
            scoped_modes = {"harness", "hybrid", "scoped_bm25", "auto", "tool_agent"}
            if intent and (previous_mode == mode or {previous_mode, mode} <= scoped_modes):
                return {
                    **intent,
                    "project": run["result"].get("space"),
                    "projects": run["result"].get("spaces"),
                    "workspace": request.get("workspace"),
                    "asked_as_of": request.get("asked_as_of", request["as_of"]),
                    "as_of": request["as_of"],
                }
        return None

    def _ticket(self, trace, space, family, kind, proposal):
        owner = self.m["spaces"][space]["owner"]
        args = (space, family, kind, proposal)
        trace.begin_write()
        inserted = self.db.execute(
            """INSERT INTO tickets(space,family,kind,proposal,owner) VALUES(?,?,?,?,?)
               ON CONFLICT(space,family,kind,proposal) WHERE status='open' DO NOTHING
               RETURNING id,owner""",
            (*args, owner),
        ).fetchone()
        if inserted:
            return inserted["id"], inserted["owner"], "create"
        existing = self.db.execute(
            """SELECT id,owner FROM tickets
               WHERE space=? AND family=? AND kind=? AND proposal=? AND status='open'""",
            args,
        ).fetchone()
        return existing["id"], existing["owner"], "link_existing"

    def _with_outdated_notice(self, trace, message, project, at, refs, fields):
        decisive = fields.get("decisive_citations", refs)
        if not project or not decisive or not fields.get("family"):
            return message
        placeholders = ",".join("?" for _ in decisive)
        ticket = self.db.execute(
            f"""SELECT t.id FROM tickets t JOIN ticket_evidence e ON e.ticket=t.id
                WHERE t.space=? AND t.family=? AND t.kind='outdated' AND t.status='open'
                AND e.ref IN ({placeholders})
                AND EXISTS (SELECT 1 FROM outdated_feedback f WHERE f.ticket=t.id AND f.as_of<=?)
                ORDER BY t.id LIMIT 1""",
            (project, fields["family"], *decisive, at),
        ).fetchone()
        if ticket:
            fields["outdated_feedback_pending"] = True
            trace.log("outdated_feedback_pending", ticket=ticket["id"])
            return (
                f"按该时点已发布的依据，{message.rstrip('。')}。"
                "有成员反馈这条规则可能已过时，待负责人核实。"
            )
        return message

    def _report_outdated(self, trace, run_id, source, note):
        result = source["result"]
        refs = sorted(set(result.get("decisive_citations", result.get("citations", []))))
        if not refs:
            raise ValueError("该回答没有可核对的规则依据")
        space, family = result["space"], result["family"]
        existing = self.db.execute(
            """SELECT t.id,t.owner,t.status FROM outdated_feedback f
               JOIN tickets t ON t.id=f.ticket WHERE f.run_id=?""",
            (run_id,),
        ).fetchone()
        if existing and existing["status"] != "open":
            return trace.finish(
                self.db, status="ticket_closed", ticket=existing["id"], owner=existing["owner"]
            )
        ticket_id, owner, action = self._ticket(trace, space, family, "outdated", " / ".join(refs))
        self.db.executemany(
            "INSERT OR IGNORE INTO ticket_evidence(ticket,ref) VALUES(?,?)",
            [(ticket_id, ref) for ref in refs],
        )
        self.db.execute(
            """INSERT INTO outdated_feedback(run_id,ticket,as_of,note,reported_at) VALUES(?,?,?,?,?)
               ON CONFLICT(run_id) DO UPDATE SET note=excluded.note WHERE excluded.note<>''""",
            (run_id, ticket_id, source["request"]["as_of"], note, timestamp()),
        )
        trace.log(
            "outdated_feedback_saved", decision=action, ticket=ticket_id, evidence_ids=refs
        )
        return trace.finish(self.db, status="ticket_open", ticket=ticket_id, owner=owner)

    def dismiss_outdated(self, actor, ticket_id):
        trace = Trace(actor, "dismiss_outdated", {"ticket": ticket_id})
        ticket = self.db.execute(
            "SELECT space,status FROM tickets WHERE id=? AND kind='outdated'", (ticket_id,)
        ).fetchone()
        owners = self.m["actors"].get(actor, {}).get("owner", [])
        if not ticket or ticket["space"] not in owners:
            return trace.finish(
                self.db, status="deny", answer="仅项目负责人可以处理这条反馈。"
            )
        if ticket["status"] == "resolved":
            raise ValueError("该反馈已随新版规则处理")
        self.db.execute("UPDATE tickets SET status='dismissed' WHERE id=?", (ticket_id,))
        return trace.finish(self.db, status="dismissed", ticket=ticket_id)

    def _resolve_outdated(self, trace, release):
        rows = self.db.execute(
            """UPDATE tickets AS t SET status='resolved',release_name=?
               WHERE t.kind='outdated' AND t.status='open' AND EXISTS (
                 SELECT 1 FROM ticket_evidence e JOIN chunks c ON c.replaces=e.ref
                 JOIN docs d ON d.id=c.doc JOIN releases r ON r.seq=d.release_seq
                 WHERE e.ticket=t.id AND r.name=? AND d.space=t.space AND c.family=t.family
               ) RETURNING id""",
            (release, release),
        ).fetchall()
        if rows:
            trace.log(
                "resolve_outdated_feedback",
                tickets=sorted(row["id"] for row in rows),
                release=release,
            )

    def vector_scores(self, embedder, query, rows):
        titles = self.doc_titles(row["doc"] for row in rows)
        texts = [f"{titles[row['doc']]}\n{row['body']}" for row in rows]
        if isinstance(embedder, BgeEmbedder):
            return embedder.scores(query, texts, db=self.db)
        return embedder.scores(query, texts)

    def _baseline_retrieve(self, trace, query, actor, release_seq, projects, k):
        pools = []
        limit = k if self.embedder is None else max(10, k * 2)
        with self._read_snapshot():
            for project in projects:
                clause, params = self._readable(actor, release_seq, project)
                rows = []
                if self.embedder is not None:
                    rows = self.db.execute(
                        """SELECT c.ref,c.doc,c.body,d.space,d.source_type,d.recorded_on
                           FROM chunks c JOIN docs d ON c.doc=d.id""" + clause + " ORDER BY c.ref",
                        params,
                    ).fetchall()
                keyword = self._rank(query, clause, params, limit=limit)
                pools.append((keyword, rows))
        return [self._baseline_rank(trace, query, keyword, rows, k, log=len(projects) == 1)
                for keyword, rows in pools]

    def _baseline_rank(self, trace, query, keyword, rows, k, *, log):
        """Rank captured baseline chunks without rule-window, authority, or conflict filtering."""
        if self.embedder is None:
            method = "FTS5/BM25"
            candidates = [
                dict(ref=row["ref"], space=row["space"], score=row["score"])
                for row in keyword
            ]
            if log:
                trace.log("retrieve", method=method, top_k=k, candidates=candidates)
            return keyword, method, {row["ref"]: row["score"] for row in keyword}

        method = "FTS5/BM25+BGE/cosine+RRF"
        if not rows:
            if log:
                trace.log(
                    "retrieve",
                    method=method,
                    embedding=self.embedder.name,
                    top_k=k,
                    candidates=[],
                )
            return [], method, {}

        by_ref = {row["ref"]: row for row in rows}
        bm25_channel = [(row["ref"], row["score"]) for row in keyword]
        scores = self.vector_scores(self.embedder, query, rows)
        vec_channel = sorted(
            zip(by_ref, scores, strict=True), key=lambda item: (-item[1], item[0])
        )[: max(12, k * 2)]
        fused = defaultdict(float)
        for channel in (bm25_channel, vec_channel):
            for rank, (ref, _) in enumerate(channel, 1):
                fused[ref] += 1 / (60 + rank)
        references = sorted(fused, key=lambda ref: (-fused[ref], ref))[:k]
        ranked = [by_ref[ref] for ref in references]
        if log:
            trace.log(
                "retrieve",
                method=method,
                embedding=self.embedder.name,
                top_k=k,
                candidates=[
                    dict(ref=ref, space=by_ref[ref]["space"], rrf=fused[ref])
                    for ref in references
                ],
            )
        return ranked, method, dict(fused)

    def _baseline(self, trace, actor, workspace, snap, context, mode, top_k=None):
        members = self.m["actors"].get(actor, {}).get("member", [])
        if not members or (workspace and workspace not in members):
            trace.log("retrieval_skipped", reason="scope_denied")
            return trace.finish(
                self.db, status="deny", answer="当前无访问权限。", citations=[]
            )
        evidence = []
        extra = {}
        query = " ".join(
            [turn["user"] for turn in context.get("history", [])]
            + [context["question"]]
        )
        if mode == "rag":
            clause, params = self._readable(actor, snap["seq"], workspace)
            ranked = self._rank(query, clause, params, limit=top_k or 10)
            trace.log(
                "retrieve",
                method="FTS5/BM25",
                candidates=[
                    dict(ref=row["ref"], space=row["space"], score=row["score"])
                    for row in ranked
                ],
            )
            evidence = [self._evidence(row) for row in ranked]
        elif mode == "flat_rag":
            ranked, _, _ = self._baseline_retrieve(trace, query, actor, snap["seq"], [None], top_k or 10)[0]
            evidence = [self._evidence(row) for row in ranked]
        elif mode == "scoped_rag":
            projects, scope_status = self._scope_projects(
                actor, workspace, context["question"]
            )
            trace.log(
                "scope",
                decision=scope_status,
                project=projects[0] if len(projects) == 1 else None,
                projects=projects,
            )
            if scope_status == "deny":
                trace.log("retrieval_skipped", reason="scope_denied")
                return trace.finish(
                    self.db, status="deny", answer="当前无访问权限。", citations=[]
                )
            if scope_status == "clarify":
                return trace.finish(
                    self.db,
                    status="clarify",
                    answer="请指定本次查询的一个项目。",
                    citations=[],
                )
            k = top_k or 10
            per_k = k if len(projects) == 1 else max(2, k // len(projects))
            pools = self._baseline_retrieve(trace, query, actor, snap["seq"], projects, per_k)
            if len(projects) == 1:
                ranked, _, _ = pools[0]
                context["resolved_project"] = self.m["spaces"][projects[0]]["name"]
            else:
                per_hits = []
                all_scores = {}
                method = "FTS5/BM25"
                for hits, method, scores in pools:
                    per_hits.append(hits)
                    for ref, val in scores.items():
                        all_scores.setdefault(ref, val)
                ranked = []
                seen_refs = set()
                pointers = [0] * len(per_hits)
                while len(ranked) < k:
                    progressed = False
                    for idx, hits in enumerate(per_hits):
                        while pointers[idx] < len(hits) and hits[pointers[idx]]["ref"] in seen_refs:
                            pointers[idx] += 1
                        if pointers[idx] < len(hits):
                            row = hits[pointers[idx]]
                            pointers[idx] += 1
                            seen_refs.add(row["ref"])
                            ranked.append(row)
                            progressed = True
                            if len(ranked) >= k:
                                break
                    if not progressed:
                        break
                score_key = "score" if self.embedder is None else "rrf"
                trace.log(
                    "retrieve",
                    method=method,
                    embedding=self.embedder.name if self.embedder is not None else None,
                    top_k=k,
                    candidates=[
                        {
                            "ref": row["ref"],
                            "space": row["space"],
                            score_key: all_scores.get(row["ref"]),
                        }
                        for row in ranked
                    ],
                )
                context["resolved_projects"] = [
                    self.m["spaces"][p]["name"] for p in projects
                ]
                context["comparison_mode"] = True
            evidence = [self._evidence(row) for row in ranked]
            extra = {
                "space": projects[0] if len(projects) == 1 else None,
                "spaces": projects,
            }
        else:
            context["bare_no_evidence"] = True
            trace.log("retrieval_skipped", reason="bare_model")

        output, problem = self.model.generate(trace, context, evidence)
        if problem in ("invalid_json", "invalid_fields", "incomplete_response"):
            trace.log("model_validation", decision="rejected", reason=problem)
            output, problem = self.model.generate(
                trace,
                context,
                evidence,
                "请根据同一份材料重新回答，只输出合法的 JSON 对象。字段名都加英文双引号，"
                '包含 "status"、"answer"、"amount"、"unit" 和 "citations"。',
            )
            if not problem:
                trace.log("model_validation", decision="accepted")
        if problem:
            if problem != "provider_error":
                trace.log("model_validation", decision="rejected", reason=problem)
            return trace.finish(
                self.db,
                status="model_error",
                answer="模型调用或输出解析失败。",
                citations=[],
                model_status=problem,
                **extra,
            )
        return trace.finish(
            self.db,
            **{
                key: output.get(key)
                for key in ("status", "answer", "citations", "amount", "unit")
            },
            model_status="ok",
            **extra,
        )

    def ask(
        self,
        actor,
        workspace,
        question,
        as_of,
        release=None,
        mode="template",
        history=(),
        continue_from=None,
        group_refs=None,
        on_trace=None,
        top_k=None,
        _writes=None,
    ):
        from .feishu import SOURCE_LOOKUP, answer_history, is_history_question

        mode = "hybrid" if mode == "harness" else "template" if mode == "subsidy_demo" else mode

        if (
            group_refs is None
            and mode not in ("bare", "rag", "flat_rag", "scoped_rag")
            and is_history_question(question)
        ):
            trace = Trace(
                actor, "ask", dict(question=question, workspace=workspace, as_of=as_of, mode=mode),
                on_event=on_trace, writes=_writes,
            )
            trace.log("feishu_history_lookup")
            return trace.finish(self.db, **answer_history(self, actor, workspace, question, as_of))
        snap = self._release(release)
        at = instant(as_of)
        request_data = dict(
            question=question,
            workspace=workspace,
            as_of=at,
            release=snap["name"],
            mode=mode,
        )
        if top_k is not None:
            request_data["top_k"] = top_k
        tr = Trace(
            actor,
            "ask",
            request_data,
            on_event=on_trace,
            writes=_writes,
        )
        context = {
            "question": question,
            "as_of": at,
            "workspace": self.m["spaces"].get(workspace, {}).get("name"),
        }
        if match := SOURCE_LOOKUP.match(question):
            return self._source_lookup(tr, actor, workspace, snap, question[match.end():], group_refs)
        if mode == "publication_check":
            if workspace not in self.m["actors"].get(actor, {}).get("member", ()):
                return tr.finish(self.db, status="deny", citations=[])
            rows, _, _ = hybrid._pool(self, actor, snap, workspace, at, group_refs)
            row = next((item for item in rows if item["ref"] == question and item["space"] == workspace), None)
            if row:
                return tr.finish(self.db, status="answer", citations=[row["ref"]], answer=row["body"], amount=row["amount"])
            return tr.finish(self.db, status="need_evidence", citations=[])
        if mode != "template" and self.model is None:
            raise ValueError("此模式需要配置模型")
        if history:
            tr.data["request"]["history"] = list(history)
        if mode in ("bare", "rag", "flat_rag", "scoped_rag"):
            if history:
                context["history"] = list(history)
            return self._baseline(tr, actor, workspace, snap, context, mode, top_k=top_k)
        if mode in ("auto", "hybrid", "scoped_bm25", "tool_agent"):
            return hybrid.ask(
                self, tr, snap, actor, workspace, question, at, mode, continue_from,
                UNITS if self.subsidy_demo else {}, group_refs, top_k=top_k
            )

        if mode != "template":
            raise ValueError("未知的问答模式")
        prior = self._prior_intent(actor, continue_from, mode) if continue_from else None
        if (self.subsidy_demo and group_refs is None
                and handles_subsidy(question, prior, [v["name"] for v in self.m["spaces"].values()], at)
                and self._scope_projects(actor, workspace, question)[1] != "compare"):
            return self._ask_subsidy_demo(tr, actor, workspace, question, snap, at, continue_from)
        return hybrid.ask(self, tr, snap, actor, workspace, question, at, mode, continue_from,
                          UNITS if self.subsidy_demo else {}, group_refs, top_k=top_k)

    def _ask_subsidy_demo(self, tr, actor, workspace, question, snap, at, continue_from):
        requested_at = at
        topics = [
            f for f, aliases in TOPICS.items() if any(a in question for a in aliases)
        ]
        resumed = None
        followup = None
        receipt = "电子回执" in question
        if not receipt and len(topics) <= 1 and continue_from:
            prior = self._prior_intent(actor, continue_from, "template")
            if prior and (not topics or topics == [prior["family"]]):
                followup = recognize(
                    question,
                    [
                        space["name"]
                        for key, space in self.m["spaces"].items()
                        if key != "team"
                    ],
                    prior["family"],
                    requested_at,
                    (*TOPICS[topics[0]], LABELS[topics[0]]) if topics else (),
                    subsidy_demo=True,
                )
                if followup:
                    resumed = prior
                    topics = [prior["family"]]
        prior_project = None
        if resumed and (workspace is None or workspace == resumed["workspace"]):
            prior_project = resumed["project"]
        project, scope_status = self._scope(actor, workspace, question, prior_project)
        tr.log("scope", decision=scope_status, project=project)

        def answer(status, message, refs=(), renderer="local_template", **fields):
            if resumed and scope_status != "deny":
                fields.update(as_of=at, release=snap["name"])
            if status == "answer":
                message = self._with_outdated_notice(
                    tr, message, project, at, refs, fields
                )
            tr.log("render", renderer=renderer, evidence_ids=list(refs))
            return tr.finish(
                self.db,
                status=status,
                answer=message,
                citations=list(refs),
                space=project,
                **fields,
            )

        if scope_status == "deny":
            tr.log("retrieval_skipped", reason="scope_denied")
            return answer("deny", "当前无访问权限。")
        if receipt and scope_status != "clarify":
            return self._answer_receipt(tr, answer, actor, project, snap["seq"], at, question)
        if resumed:
            tr.log(
                "resume_intent",
                source_run_id=continue_from,
                family=topics[0],
                previous_project=resumed["project"],
                project=project,
            )
        tr.log("intent", matched_families=topics)
        special = None
        if len(topics) == 1:
            family = topics[0]
            if family in SPECIAL_SCOPES and SPECIAL_SCOPES[family][0] in question:
                special = SPECIAL_SCOPES[family][0]
            elif resumed and LABELS[family] not in question:
                normal_scope = "普通场次" if family == "kit" else "正式驻场员工"
                if normal_scope not in question:
                    special = resumed.get("special")
            tr.data["continuation"] = {"family": family, "special": special}
        if scope_status == "clarify":
            return answer("clarify", "请指定本次查询的一个项目。")
        if len(topics) != 1:
            return answer(
                "clarify",
                "请指定要查询的补贴事项。当前支持午餐、夜间返程和现场物料额度。",
            )
        scope_clause, scope_params = self._readable(actor, snap["seq"], project)
        clause = scope_clause + (" AND c.family=? AND NOT EXISTS (SELECT 1 FROM knowledge_retirements k "
                                 "WHERE k.ref=c.ref AND k.release_seq<=? AND k.effective_from<=?) ")
        params = (*scope_params, family, snap["seq"], at)
        ranked = self._rank(question + " " + " ".join(TOPICS[family]), clause, params)
        tr.log(
            "retrieve",
            family=family,
            method="FTS5/BM25",
            candidates=[
                dict(ref=row["ref"], space=row["space"], score=row["score"])
                for row in ranked
            ],
        )
        if not ranked and not special:
            return answer(
                "need_evidence", "授权范围内没有找到该事项的依据。", family=family
            )
        rows = self.db.execute(
            "SELECT c.*,d.space,d.source_type,d.recorded_on,d.digest FROM chunks c JOIN docs d ON c.doc=d.id "
            + clause
            + " ORDER BY c.ref",
            params,
        ).fetchall()
        if followup:
            reason = "caller_as_of"
            if followup.date_error:
                reason = "ambiguous_date"
            elif followup.requested_date:
                at, reason = followup.requested_date, "explicit_date"
            elif followup.after_effective:
                dates = sorted(
                    {
                        row["starts"]
                        for row in rows
                        if row["space"] == project
                        and row["amount"] is not None
                        and row["starts"] > resumed["as_of"]
                    }
                )
                if len(dates) == 1:
                    at, reason = dates[0], "signed_effective_at"
                    if requested_at != resumed["asked_as_of"] and requested_at >= at:
                        at, reason = requested_at, "caller_after_effective_at"
                else:
                    reason = (
                        "ambiguous_effective_at" if dates else "missing_effective_at"
                    )
            elif followup.same_time or requested_at == resumed["asked_as_of"]:
                at, reason = resumed["as_of"], "previous_as_of"
            tr.data["request"].update(asked_as_of=requested_at, as_of=at)
            tr.log(
                "resolve_as_of",
                reason=reason,
                previous_as_of=resumed["as_of"],
                requested_as_of=requested_at,
                as_of=at,
                release=snap["name"],
            )
            if reason == "ambiguous_date":
                return answer(
                    "clarify", "请指定一个有效的查询日期和时刻。", family=family
                )
            if reason in ("ambiguous_effective_at", "missing_effective_at"):
                message = (
                    "该事项有多个已签发生效时点。请指定要查的日期和时刻。"
                    if dates
                    else "当前快照缺少可确认的新规生效时点。请提供具体日期，或在负责人发布后再查。"
                )
                return answer("clarify", message, family=family)
        active = [r for r in rows if r["amount"] is not None and r["starts"] <= at]
        replaced = {r["replaces"] for r in active}
        winners = []
        for r in rows:
            if r["amount"] is None:
                reason = "not_signed_limit"
            elif r["starts"] > at:
                reason = "not_yet_effective"
            elif r["ref"] in replaced:
                reason = "superseded"
            else:
                reason = "effective"
                winners.append(r)
            tr.log(
                "rule_check",
                ref=r["ref"],
                source_type=r["source_type"],
                **source_authority(r["source_type"]),
                valid_from=r["starts"],
                replaces=r["replaces"],
                decision=reason,
            )
        if special:
            extra = self._rank(SPECIAL_SCOPES[family][1], scope_clause, scope_params)
            tr.log(
                "retrieve",
                scope_retry=True,
                project=project,
                family=family,
                method="FTS5/BM25",
                candidates=[
                    dict(ref=row["ref"], space=row["space"], score=row["score"])
                    for row in extra
                ],
            )
            refs = [row["ref"] for row in winners]
            proposal = f"核实{special}适用的{LABELS[family]}规则"
            ticket, owner, decision = self._ticket(
                tr, project, family, "supplement", proposal
            )
            leads = [
                row["ref"]
                for row in extra
                if special in row["body"] and row["ref"] not in refs
            ]
            tr.log(
                "supplement_ticket",
                ticket=ticket,
                owner=owner,
                decision=decision,
                evidence_ids=refs,
                follow_up_candidates=leads,
            )
            if winners and family == "meal":
                explanation = "现有午餐条款适用于正式驻场员工。"
            elif winners and family == "kit":
                explanation = "现有物料额度条款适用于普通场次。"
            else:
                explanation = ""
            return answer(
                "need_evidence",
                f"{explanation}缺少可确认{special}标准的专项依据，已将补证单交给{owner}。",
                refs,
                family=family,
                ticket=ticket,
                owner=owner,
            )
        if not winners:
            return answer(
                "need_evidence", "该时点缺少有效的已签发条款。", family=family
            )
        project_rules = [row for row in winners if row["space"] == project]
        if len({row["amount"] for row in project_rules}) > 1:
            refs = [row["ref"] for row in project_rules]
            ticket, owner, decision = self._ticket(
                tr, project, family, "confirm", "同级条款冲突 " + " / ".join(refs)
            )
            self.db.executemany(
                "INSERT OR IGNORE INTO ticket_evidence(ticket,ref) VALUES(?,?)",
                [(ticket, ref) for ref in refs],
            )
            for row in project_rules:
                tr.log(
                    "evidence",
                    ref=row["ref"],
                    source_sha256=row["digest"],
                    quote=row["body"],
                )
            tr.log(
                "conflict_ticket",
                ticket=ticket,
                owner=owner,
                decision=decision,
                evidence_ids=refs,
            )
            alternatives = "；".join(
                f"{row['ref']} 为 {row['amount']} 元/{UNITS[family]}"
                for row in project_rules
            )
            return answer(
                "conflict",
                f"两份或以上同时有效的正式条款给出了不同口径。{alternatives}。已提交给{owner}确认。",
                refs,
                family=family,
                ticket=ticket,
                owner=owner,
            )
        if len({row["amount"] for row in winners}) > 1:
            return answer(
                "need_evidence", "项目与通用口径的适用关系需要确认。", family=family
            )
        r = (project_rules or winners)[0]
        value = r["amount"]
        unit = UNITS[family]
        scope_name = self.m["spaces"][project]["name"]
        refs = [r["ref"]]
        renderer = "local_template"
        fields = {}
        tr.log("evidence", ref=r["ref"], source_sha256=r["digest"], quote=r["body"],
               source_type=r["source_type"], **source_authority(r["source_type"]))
        msg = f"{scope_name}{LABELS[family]}上限为 {value} 元/{unit}。"
        if resumed:
            msg = f"按 {at[:19].replace('T', ' ')}（北京时间）的口径，{msg}"
        if family == "ride":
            msg += "同一车次不按人头叠加。"
        advisory = self._advisory_amounts(
            tr, question, rows, project, family, at, value
        )
        if advisory:
            advisory_refs = [ref for ref, _, _ in advisory]
            for ref, amounts, kind in advisory:
                values = "、".join(f"{amount} 元" for amount in amounts)
                if kind == "case":
                    msg += f"{ref} 中的 {values} 是当次支出，仅供复盘参考。"
                else:
                    msg += f"{ref} 中的 {values} 仍是提议或讨论，未作为现行额度。"
            fields.update(decisive_citations=refs, advisory_citations=advisory_refs)
            refs = refs + advisory_refs
        return answer(
            "answer",
            msg,
            refs,
            renderer=renderer,
            family=family,
            amount=value,
            unit=unit,
            **fields,
        )

    def feedback(self, actor, run_id, proposal="", kind="change_request"):
        tr = Trace(actor, "feedback", {"source_run": run_id})
        source = self.db.execute(
            "SELECT data FROM runs WHERE id=? AND actor=? AND operation='ask'",
            (run_id, actor),
        ).fetchone()
        if not source:
            return tr.finish(self.db, status="deny", answer="当前无访问权限。")
        original = json.loads(source["data"])
        result = original["result"]
        if result["status"] != "answer" or "family" not in result:
            raise ValueError("当前接口接受针对已答规则的改动建议")
        space, family = result["space"], result["family"]
        proposal = " ".join(proposal.split())
        if kind == "outdated":
            return self._report_outdated(tr, run_id, original, proposal)
        if not proposal:
            raise ValueError("请提供修改建议")
        ticket_id, owner, action = self._ticket(
            tr, space, family, "change_request", proposal
        )
        feedback_id = self.db.execute(
            "INSERT INTO feedback(run_id,ticket) VALUES(?,?)", (run_id, ticket_id)
        ).lastrowid
        tr.log(
            "feedback_saved",
            decision=action,
            ticket=ticket_id,
            feedback=feedback_id,
            space=space,
            family=family,
            owner=owner,
            proposal=proposal,
        )
        return tr.finish(self.db, status="ticket_open", ticket=ticket_id, owner=owner)

    def publish(self, actor, ticket_id, release):
        tr = Trace(actor, "publish", {"ticket": ticket_id, "release": release})
        ticket = self.db.execute(
            "SELECT * FROM tickets WHERE id=?", (ticket_id,)
        ).fetchone()
        owners = self.m["actors"].get(actor, {}).get("owner", [])
        if not ticket or ticket["space"] not in owners:
            tr.log("authorize", decision="deny")
            return tr.finish(self.db, status="deny", answer="当前无发布权限。")
        tr.log("authorize", decision="owner", space=ticket["space"])
        if ticket["kind"] == "supplement":
            raise ValueError("现有发布入口用于变更已确认的额度，补证单需要专项签发依据")
        if ticket["status"] == "resolved" and ticket["release_name"] == release:
            tr.log("already_published", release=release)
            return tr.finish(
                self.db, status="published", release=release, ticket=ticket_id
            )
        spec = self.m["releases"].get(release, {})
        ids = spec.get("add", [])
        if (
            not ids
            or ticket["status"] != "open"
            or spec.get("parent") != self._release()["name"]
        ):
            raise ValueError("发布清单、工单状态或父快照不匹配")
        if any(self.docs[d]["space"] != ticket["space"] for d in ids):
            raise ValueError("签发单与工单项目不匹配")
        self._load(release, ids, tr)
        seq = self._release(release)["seq"]
        supported = self.db.execute(
            """SELECT 1 FROM chunks c JOIN docs d ON d.id=c.doc
            WHERE d.release_seq=? AND c.family=? AND c.amount IS NOT NULL AND c.replaces IS NOT NULL""",
            (seq, ticket["family"]),
        ).fetchone()
        if not supported:
            raise ValueError("签发单没有该工单对应的规则变更")
        self._resolve_outdated(tr, release)
        if ticket["kind"] == "outdated" and self.db.execute(
            "SELECT status FROM tickets WHERE id=?", (ticket_id,)
        ).fetchone()["status"] != "resolved":
            raise ValueError("签发单没有替代反馈所指的规则版本")
        self.db.execute(
            "UPDATE tickets SET status='resolved',release_name=? WHERE id=?",
            (release, ticket_id),
        )
        tr.log("resolve_ticket", ticket=ticket_id, release=release)
        return tr.finish(self.db, status="published", release=release, ticket=ticket_id)


def execute(db, h, command, **params):
    online = command == "ask" and params.get("mode") in {
        "auto", "tool_agent", "hybrid", "harness", "scoped_bm25", "bare", "rag", "flat_rag", "scoped_rag",
    }
    if online and not db.in_transaction:
        with write_transaction(db, deferred=True) as writes:
            return h.ask(**params, _writes=writes)
    with write_transaction(db):
        return getattr(h, command)(**params)
