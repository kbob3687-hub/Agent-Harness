"""FastAPI web layer exposing Agent Harness QA, review, timeline, and eval endpoints."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .embeddings import BgeEmbedder
from .feishu import FeishuClient, FeishuError, bind, change_for_review, recent_changes, stage_review
from .feishu_bot import DEMO_PREFIX, authorized_group, group_demo_answer, group_message_answer
from .feishu_feedback import decide as decide_feishu_feedback
from .grounded_model import GroundedChatModel
from .harness import Harness, ROOT, TZ, encode, execute, instant
from .model_client import ChatModel
from .raw_ingest import ExtractionModel, MAX_FILE_BYTES, stage_sources
from .source_authority import source_authority
from .tool_agent import ToolCallingChatModel

DB_PATH = Path(os.environ.get("AGENT_HARNESS_DB", ROOT / "local.sqlite3"))
RAW_FIXTURES_DIR = ROOT / "evaluation" / "fixtures" / "raw-ingest"
RAW_STAGED_DIR = ROOT / "runs" / "raw-ingest-dev-02"
FRONTEND_DIST = ROOT / "frontend" / "dist"
EVAL_ARCHIVES = {
    "blind_eval": "blind-eval-01",
    "auto_route": "auto-dev-02",
    "synonym_ablation": "synonym-ablation-01",
    "dev_v1": "dev-deepseek-v1-full",
    "dev_v2": "dev-deepseek-v2-full",
    "early_holdout": "holdout-deepseek-01",
    "hard_eval": "hard-eval-02",
}

SAMPLE_ARTIFACT_MAP = {
    "巡展工作台产品说明.md": ("qinghe", "001-44c3eb698ec7.json"),
    "周五复盘随记.txt": ("qinghe", "002-9f8b3e90ad60.json"),
    "撤场群聊摘录.txt": ("qinghe", "003-97973c534ff9.json"),
}

DEMO_PRESETS = [
    {
        "id": "ride_routine",
        "title": "常规问答 · 夜间打车",
        "tag": "基础规则",
        "actor": "dual",
        "workspace": "qinghe",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "青禾收场后两个人打一辆车，最高报多少？",
    },
    {
        "id": "cross_project_deny",
        "title": "权限隔离 · 跨项目越权",
        "tag": "安全拦截",
        "actor": "q_reader",
        "workspace": "yunfan",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "云帆正式驻场员工午餐补贴标准是多少？",
    },
    {
        "id": "conflict_ticket",
        "title": "同级冲突 · 暂停定案建工单",
        "tag": "冲突治理",
        "actor": "y_reader",
        "workspace": "yunfan",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "城区自提的云帆普通印刷单，加急取件到底按35还是55？给我可执行口径。",
    },
    {
        "id": "receipt_lost",
        "title": "异常补证 · 电子回执遗失",
        "tag": "补证工单",
        "actor": "dual",
        "workspace": "qinghe",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "青禾交通报销的电子回执找不到了，可以用截图代替吗？",
    },
    {
        "id": "receipt_clarify",
        "title": "主动澄清 · 回执适用范围",
        "tag": "费用类型待确认",
        "actor": "dual",
        "workspace": "qinghe",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "青禾活动报销的电子回执丢了，可以用截图代替吗？",
    },
    {
        "id": "kit_rule_switch",
        "title": "新旧切换 · 物料采购上限",
        "tag": "时效演示",
        "actor": "dual",
        "workspace": "qinghe",
        "as_of": "2026-11-29T09:30:00+08:00",
        "question": "青禾普通场次的现场物料采购按现行规则每场上限多少？",
    },
    {
        "id": "venue_retrieval",
        "title": "多步追证 · 场地押金",
        "tag": "场地审批依据",
        "mode": "tool_agent",
        "actor": "dual",
        "workspace": "qinghe",
        "as_of": "2026-11-22T10:00:00+08:00",
        "question": "青禾场地可退押金找谁批？",
    },
]

_EMBEDDER: BgeEmbedder | None = None
_EMBEDDER_LOCK = Lock()
_COMPARE_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="eval-compare")
MODES = {
    "template", "subsidy_demo", "auto", "tool_agent", "hybrid", "harness",
    "scoped_bm25", "scoped_rag", "flat_rag", "rag", "bare",
}


def _get_embedder() -> BgeEmbedder:
    global _EMBEDDER
    with _EMBEDDER_LOCK:
        if _EMBEDDER is None:
            _EMBEDDER = BgeEmbedder()
        return _EMBEDDER


def _ensure_db() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=10)
    try:
        if (not db.execute("SELECT 1 FROM sqlite_master WHERE name='releases'").fetchone()
                or not db.execute("SELECT 1 FROM releases LIMIT 1").fetchone()):
            h = Harness(db)
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM releases LIMIT 1").fetchone():
                    h.ingest()
        return db
    except Exception:
        db.close()
        raise


def _resolve_api_key(header_key: str | None) -> str | None:
    if header_key and header_key.strip():
        return header_key.strip()
    env_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    return env_key or None


def _review_source_text(row, db, *, full: bool) -> str:
    if Path(row["source"]).name == row["source"] and row["source"] in SAMPLE_ARTIFACT_MAP:
        sample = RAW_FIXTURES_DIR / row["source"]
        if sample.is_file():
            content = sample.read_bytes()
            if hashlib.sha256(content).hexdigest() == row["digest"]:
                return content.decode("utf-8-sig")
    if full:
        stored = db.execute(
            "SELECT content FROM web_raw_sources WHERE space=? AND digest=?",
            (row["space"], row["digest"]),
        ).fetchone()
        if stored:
            return stored["content"]
    return row["quote"]


def _read_source_text(doc_id: str, h: Harness, db: sqlite3.Connection) -> dict[str, Any] | None:
    if doc_id in h.docs:
        meta = h.docs[doc_id]
        path = h.pack / meta["path"]
        indexed = db.execute("SELECT digest FROM docs WHERE id=?", (doc_id,)).fetchone()
        if path.is_file() and indexed and hashlib.sha256(raw := path.read_bytes()).hexdigest() == indexed["digest"]:
            return {
                "doc_id": doc_id,
                "title": meta["title"],
                "path": meta["path"],
                "content": raw.decode("utf-8-sig"),
            }
    row = db.execute(
        "SELECT r.* FROM raw_candidates r JOIN chunks c ON c.ref=r.published_ref WHERE c.doc=?",
        (doc_id,),
    ).fetchone()
    if row:
        return {
            "doc_id": doc_id,
            "title": row["source"],
            "path": row["source"],
            "content": _review_source_text(row, db, full=False),
            "start_offset": row["start_offset"],
            "end_offset": row["end_offset"],
        }
    return None


def _enrich_citations(
    refs: list[str], h: Harness, db: sqlite3.Connection, actor: str, release: str | None,
    project: str | None,
) -> list[dict[str, Any]]:
    if not refs:
        return []
    items = []
    scope, params = h._readable(actor, h._release(release)["seq"], project)
    rows = db.execute(
        """SELECT c.ref, c.doc, c.family, c.body, c.amount, coalesce(w.starts,c.starts) AS starts,
                  coalesce(w.replaces,c.replaces) AS replaces,
                  d.space, d.source_type, d.visibility, d.recorded_on, d.digest,
                  w.ends
           FROM chunks c
           JOIN docs d ON d.id = c.doc
           LEFT JOIN rule_windows w ON w.ref = c.ref
           """ + scope + " AND c.ref IN (SELECT value FROM json_each(?))",
        (*params, encode(refs)),
    ).fetchall()
    titles = h.doc_titles(row["doc"] for row in rows)
    by_ref = {row["ref"]: row for row in rows}
    for ref in dict.fromkeys(refs):
        row = by_ref.get(ref)
        if row is None:
            continue
        raw_row = db.execute(
            "SELECT id, source, digest, start_offset, end_offset, quote, approved_by FROM raw_candidates WHERE published_ref=?",
            (ref,),
        ).fetchone()
        doc_info = _read_source_text(row["doc"], h, db)
        predecessor = row["replaces"]
        if predecessor and not _visible_refs([predecessor], h, actor, h._release(release)["seq"], project):
            predecessor = None
        source = db.execute(
            "SELECT url,revision FROM feishu_source_versions WHERE indexed_doc=?", (row["doc"],)
        ).fetchone()
        items.append(
            {
                "ref": row["ref"],
                "doc": row["doc"],
                "title": titles[row["doc"]],
                "space": row["space"],
                "space_name": h.m["spaces"].get(row["space"], {}).get("name", row["space"]),
                "family": row["family"],
                "body": row["body"],
                "amount": row["amount"],
                "starts": row["starts"],
                "ends": row["ends"],
                "replaces": predecessor,
                "source_type": row["source_type"],
                **source_authority(row["source_type"]),
                "feishu_url": source["url"] if source else None,
                "feishu_revision": source["revision"] if source else None,
                "visibility": row["visibility"],
                "recorded_on": row["recorded_on"],
                "digest": row["digest"],
                "raw_source": dict(raw_row) if raw_row else None,
                "document": doc_info,
            }
        )
    return items


def _visible_refs(refs, h, actor, snapshot_seq, project=None):
    if not refs:
        return set()
    scope, params = h._readable(actor, snapshot_seq, project)
    placeholders = ",".join("?" for _ in refs)
    return {
        row["ref"] for row in h.db.execute(
            "SELECT c.ref FROM chunks c JOIN docs d ON c.doc=d.id"
            + scope + f" AND c.ref IN ({placeholders})",
            (*params, *refs),
        )
    }


class AskRequest(BaseModel):
    actor: str
    workspace: str | None = None
    question: str
    as_of: str = Field(default_factory=lambda: datetime.now(TZ).isoformat())
    release: str | None = None
    mode: str = "auto"
    continue_from: str | None = None
    feishu_message_id: str | None = None


class FeedbackRequest(BaseModel):
    actor: str
    run_id: str
    proposal: str = Field(default="", max_length=2000)
    kind: Literal["change_request", "outdated"] = "change_request"


class DismissFeedbackRequest(BaseModel):
    actor: str


class PublishTicketRequest(BaseModel):
    actor: str
    ticket_id: int
    release: str = "R1"


class StageSampleRequest(BaseModel):
    actor: str
    workspace: str = "qinghe"
    sample_name: str


class FeishuBindRequest(BaseModel):
    actor: str
    workspace: str
    url: str = Field(max_length=2048)


class FeishuStageRequest(BaseModel):
    actor: str
    workspace: str


class StageSourceRequest(BaseModel):
    actor: str
    workspace: str
    filename: str = Field(max_length=200)
    content: str = Field(max_length=MAX_FILE_BYTES)


class ApproveCandidateRequest(BaseModel):
    actor: str
    candidate: int
    family: str
    effective_from: str
    rule_text: str | None = None
    rule_value: str | None = None
    project: str | None = None
    replaces: str | None = None
    amount: int | None = None
    unit: str | None = None
    operation: Literal["parallel", "replace", "withdraw"] | None = None
    conditions: dict[str, str] | None = None
    source_type: Literal["sop", "policy", "minutes", "chat", "case"] = "sop"


class PublishCandidateRequest(BaseModel):
    actor: str
    candidate: int
    revision: int


class RollbackCandidateRequest(BaseModel):
    actor: str
    candidate: int
    effective_from: str | None = None


class CompareRequest(BaseModel):
    actor: str = "dual"
    workspace: str = "qinghe"
    as_of: str = "2026-11-22T10:00:00+08:00"
    question: str
    release: str | None = None
    modes: list[str] = Field(default_factory=lambda: ["bare", "rag", "auto"], min_length=1, max_length=9)


async def _bind_request_actor(request: Request):
    """Trusted deployments bind actor IDs to credentials. Local demos can switch actors."""
    configured = os.environ.get("AGENT_HARNESS_ACTOR_TOKENS")
    if configured is None:
        return
    if request.url.path == "/api/ask" and authorized_group(
        request.headers.get("x-feishu-group-id"), request.headers.get("x-feishu-group-token")
    ):
        return
    try:
        credentials = json.loads(configured)
        valid = isinstance(credentials, dict) and bool(credentials) and all(
            isinstance(secret, str) and secret and actor for actor, secret in credentials.items()
        ) and len(set(credentials.values())) == len(credentials)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise HTTPException(503, "服务端身份配置无效。")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    actor = next((name for name, secret in credentials.items()
                  if hmac.compare_digest(token.encode(), secret.encode())), None)
    if scheme.lower() != "bearer" or actor is None:
        raise HTTPException(401, "需要有效的团队访问凭据。")
    if request.method == "POST":
        try:
            body = await request.json()
        except ValueError as exc:
            raise HTTPException(400, "请求正文必须为 JSON 对象。") from exc
        expected = body.get("actor") if isinstance(body, dict) else None
    elif request.url.path in {
        "/api/knowledge",
        "/api/tickets",
        "/api/review/candidates",
        "/api/feishu/changes",
        "/api/governance/health",
    }:
        expected = request.query_params.get("actor")
    else:
        expected = actor
    if expected != actor:
        raise HTTPException(403, "请求身份与团队凭据不一致。")
    request.state.actor = actor


app = FastAPI(title="Agent Harness Workbench API", version="0.1.0", dependencies=[Depends(_bind_request_actor)])


@app.get("/api/meta")
def get_meta(x_deepseek_key: str | None = Header(default=None), request: Request = None):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        releases = [
            {"seq": r["seq"], "name": r["name"], "manifest_sha": r["manifest_sha"]}
            for r in db.execute("SELECT seq, name, manifest_sha FROM releases ORDER BY seq")
        ]
        available_releases = list(h.m.get("releases", {}).keys())
        return {
            "actors": {actor: data for actor, data in h.m["actors"].items()
                       if request is None or getattr(request.state, "actor", actor) == actor},
            "spaces": h.m["spaces"],
            "releases": releases,
            "available_releases": available_releases,
            "has_api_key": _resolve_api_key(x_deepseek_key) is not None,
            "presets": DEMO_PRESETS,
            "db_path": str(DB_PATH),
        }


@app.post("/api/ask")
def post_ask(
    req: AskRequest,
    x_deepseek_key: str | None = Header(default=None),
    x_feishu_group_id: Annotated[str | None, Header()] = None,
    x_feishu_group_token: Annotated[str | None, Header()] = None,
):
    if x_feishu_group_id is not None or x_feishu_group_token is not None:
        if not authorized_group(x_feishu_group_id, x_feishu_group_token):
            raise HTTPException(status_code=403, detail="飞书群问答凭据无效。")
        if (match := DEMO_PREFIX.match(req.question)) and (pack := os.environ.get("FEISHU_GROUP_DEMO_PACK")):
            with closing(sqlite3.connect(Path(pack) / "group.sqlite3", timeout=10)) as db:
                h = Harness(db, pack=Path(pack))
                if key := os.environ.get("FEISHU_GROUP_DEMO_API_KEY", "").strip():
                    with closing(ToolCallingChatModel.connect(key)) as model:
                        h.model = model
                        return {"result": group_demo_answer(h, req.question[match.end():2000])}
                return {"result": group_demo_answer(h, req.question[match.end():2000])}
        with closing(_ensure_db()) as db:
            return {"result": group_message_answer(Harness(db), x_feishu_group_id,
                                                   req.feishu_message_id, req.question[:2000])}
    return _run_ask(req, _validate_ask(req, x_deepseek_key))


def _validate_ask(req: AskRequest, header_key: str | None) -> str | None:
    api_key = _resolve_api_key(header_key)
    if req.mode not in MODES:
        raise HTTPException(status_code=400, detail="未知的推理模式。")
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="请输入业务问题。")
    if req.mode not in ("template", "subsidy_demo") and not api_key:
        raise HTTPException(
            status_code=400,
            detail="当前未检测到 DEEPSEEK_API_KEY。请切换为「template 离线演示模式」，或在右上角临时填入 DeepSeek API Key。",
        )
    return api_key


def _run_ask(req: AskRequest, api_key: str | None, *, on_trace=None):
    mode = req.mode
    ask_params = dict(
        actor=req.actor, workspace=req.workspace, question=req.question, as_of=req.as_of,
        release=req.release or None, continue_from=req.continue_from or None,
        on_trace=on_trace,
    )
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            if mode in ("template", "subsidy_demo"):
                trace = execute(db, h, "ask", mode=mode, **ask_params)
            else:
                hybrid_mode = mode in ("harness", "hybrid")
                if mode in ("auto", "tool_agent"):
                    adapter = ToolCallingChatModel
                elif hybrid_mode or mode == "scoped_bm25":
                    adapter = GroundedChatModel
                else:
                    adapter = ChatModel
                with closing(adapter.connect(api_key)) as model:
                    h.model = model
                    if hybrid_mode or mode == "auto":
                        h.embedder = _get_embedder()
                    elif mode in ("flat_rag", "scoped_rag"):
                        try:
                            h.embedder = _get_embedder()
                        except ValueError:
                            h.embedder = None
                    trace = execute(db, h, "ask", mode=mode, **ask_params)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        result = trace["result"]
        citations = list(result.get("citations") or [])
        for extra_key in ("decisive_citations", "advisory_citations"):
            for ref in result.get(extra_key) or []:
                if ref not in citations:
                    citations.append(ref)
        spaces = result.get("spaces") or ([result["space"]] if result.get("space") else [])
        resolved = _enrich_citations(
            citations, h, db, req.actor, result.get("release") or req.release or None,
            None if (mode in {"bare", "rag", "flat_rag"} or len(spaces) > 1) else result.get("space"),
        )
        if len(spaces) > 1:
            allowed_spaces = set(spaces) | {"team"}
            resolved = [item for item in resolved if item["space"] in allowed_spaces]
        model_inputs = [e for e in trace["events"] if e["step"] == "model_input"]
        sent = list(dict.fromkeys(
            ref for event in model_inputs for ref in event.get("evidence_ids", [])
        ))
        project = req.workspace or result.get("space")
        snapshot_seq = h._release(result.get("release") or req.release or None)["seq"] if sent else 0
        readable = _visible_refs(sent, h, req.actor, snapshot_seq)
        if len(spaces) > 1:
            scoped = set().union(
                *(_visible_refs(sent, h, req.actor, snapshot_seq, sp) for sp in spaces)
            )
            has_scope = True
        elif project:
            scoped = _visible_refs(sent, h, req.actor, snapshot_seq, project)
            has_scope = True
        else:
            scoped = set()
            has_scope = False
        return {
            "run_id": trace["run_id"],
            "request": trace["request"],
            "result": result,
            "events": trace["events"],
            "resolved_citations": resolved,
            "model_scope": {
                "calls": len(model_inputs),
                "sent": len(sent),
                "unreadable": len(set(sent) - readable),
                "outside_project": len(readable - scoped) if has_scope else None,
            },
        }


@app.post("/api/ask/stream")
async def post_ask_stream(req: AskRequest, x_deepseek_key: str | None = Header(default=None)):
    api_key = _validate_ask(req, x_deepseek_key)

    async def updates():
        loop = asyncio.get_running_loop()
        packets: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

        def send(kind, **payload):
            line = encode({"type": kind, **payload}) + "\n"
            loop.call_soon_threadsafe(packets.put_nowait, (kind, line))

        def progress(event):
            # Publish stage markers while the run is active. The final response retains the full trace.
            visible_keys = ("step", "elapsed_ms", "scope_retry", "path")
            send("trace", event={key: event[key] for key in visible_keys if key in event})

        def run():
            try:
                send("result", response=_run_ask(req, api_key, on_trace=progress))
            except HTTPException as exc:
                send("error", message=exc.detail)
            except Exception:
                logging.getLogger(__name__).exception("Streaming ask failed")
                send("error", message="问答执行失败，请查看后端日志。")

        task = asyncio.create_task(run_in_threadpool(run))
        try:
            while True:
                kind, line = await packets.get()
                yield line
                if kind != "trace":
                    break
        finally:
            # Allow a started run to persist its result if the browser disconnects.
            await asyncio.shield(task)

    return StreamingResponse(
        updates(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.post("/api/feedback")
def post_feedback(req: FeedbackRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "feedback",
                actor=req.actor,
                run_id=req.run_id,
                proposal=req.proposal,
                kind=req.kind,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "run_id": trace["run_id"],
            "result": trace["result"],
            "events": trace["events"],
        }


@app.post("/api/tickets/{ticket_id}/dismiss")
def post_dismiss_feedback(ticket_id: int, req: DismissFeedbackRequest):
    with closing(_ensure_db()) as db:
        try:
            trace = execute(db, Harness(db), "dismiss_outdated", actor=req.actor, ticket_id=ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if trace["result"]["status"] == "deny":
            raise HTTPException(status_code=403, detail=trace["result"]["answer"])
        return trace["result"]


@app.get("/api/tickets")
def get_tickets(actor: str = "dual"):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        actor_info = h.m["actors"].get(actor, {})
        members = set(actor_info.get("member", []))
        owners = set(actor_info.get("owner", []))
        if not members:
            return {"tickets": []}
        rows = db.execute(
            "SELECT * FROM tickets ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC"
        ).fetchall()
        items = []
        snapshot_seq = h._release()["seq"]
        for row in rows:
            if row["space"] not in members:
                continue
            is_owner = row["space"] in owners
            if row["kind"] == "outdated" and not is_owner:
                continue
            ev_rows = db.execute(
                """SELECT c.ref,c.doc,c.body FROM ticket_evidence e
                   JOIN chunks c ON c.ref=e.ref WHERE e.ticket=? ORDER BY c.ref""",
                (row["id"],),
            ).fetchall()
            fb_rows = db.execute(
                "SELECT run_id FROM feedback WHERE ticket=? ORDER BY id DESC LIMIT 5",
                (row["id"],),
            ).fetchall()
            details = {}
            refs = [e["ref"] for e in ev_rows]
            visible = _visible_refs(refs, h, actor, snapshot_seq, row["space"])
            if row["kind"] != "outdated" and len(visible) != len(refs):
                continue
            if row["kind"] == "outdated":
                titles = h.doc_titles(entry["doc"] for entry in ev_rows if entry["ref"] in visible)
                evidence = [
                    {"ref": entry["ref"], "title": titles[entry["doc"]], "body": entry["body"]}
                    for entry in ev_rows if entry["ref"] in visible
                ]
                reports = db.execute(
                    """SELECT f.run_id,f.note,f.reported_at,r.actor FROM outdated_feedback f
                       JOIN runs r ON r.id=f.run_id WHERE f.ticket=? ORDER BY f.reported_at DESC,f.run_id""",
                    (row["id"],),
                ).fetchall()
                fb_rows = reports[:5]
                refs = [entry["ref"] for entry in evidence]
                details = {
                    "proposal": "有成员反馈引用的规则可能已过时，请核对原文。",
                    "evidence": evidence,
                    "report_count": len(reports),
                    "reports": [
                        {
                            "run_id": report["run_id"],
                            "note": report["note"],
                            "reported_at": report["reported_at"],
                            "reporter": h.m["actors"].get(report["actor"], {}).get("label", report["actor"]),
                        }
                        for report in reports if report["note"] and len(visible) == len(ev_rows)
                    ],
                }
            items.append(
                {
                    **dict(row),
                    **details,
                    "space_name": h.m["spaces"].get(row["space"], {}).get("name", row["space"]),
                    "is_owner": is_owner,
                    "evidence_refs": refs,
                    "run_ids": [f["run_id"] for f in fb_rows],
                }
            )
        return {"tickets": items}


@app.post("/api/publish")
def post_publish(req: PublishTicketRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "publish",
                actor=req.actor,
                ticket_id=req.ticket_id,
                release=req.release,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "run_id": trace["run_id"],
            "result": trace["result"],
            "events": trace["events"],
        }


def _knowledge_items(
    h: Harness,
    db: sqlite3.Connection,
    actor: str,
    as_of: str | None,
    release: str | None,
    workspace: str | None,
):
    snap = dict(h._release(release or None))
    at = instant(as_of or datetime.now(TZ).isoformat())
    scope, params = h._readable(actor, snap["seq"], workspace)
    readable = db.execute(
        """SELECT c.ref, c.doc, c.family, c.body, c.amount, c.starts, coalesce(w.replaces,c.replaces) AS replaces,
                  d.space, d.source_type, d.visibility, d.recorded_on, r.name as release_name,
                  w.starts as win_starts, w.ends as win_ends
           FROM chunks c
           JOIN docs d ON d.id = c.doc
           JOIN releases r ON r.seq = d.release_seq
           LEFT JOIN rule_windows w ON w.ref = c.ref
           """ + scope + " ORDER BY d.space, c.family, c.id",
        params,
    ).fetchall()
    readable_refs = {row["ref"] for row in readable}
    retired = {row["ref"]: row["reason"] for row in db.execute(
        "SELECT ref,reason FROM knowledge_retirements WHERE release_seq<=? AND effective_from<=? ORDER BY release_seq",
        (snap["seq"], at),
    ) if row["ref"] in readable_refs}
    superseded_refs = {
        row["replaces"] for row in readable if row["replaces"]
        and row["source_type"] in {"sop", "policy"}
        and (row["win_starts"] or row["starts"] or "") <= at
    }
    titles = h.doc_titles(row["doc"] for row in readable)
    items = []
    for row in readable:
        starts = row["win_starts"] or row["starts"]
        ends = row["win_ends"]
        if row["ref"] in retired:
            state = "withdrawn" if retired[row["ref"]] in ("withdraw", "rollback") else "superseded"
        elif row["source_type"] not in ("sop", "policy"):
            state = "proposal"
        elif row["ref"] in superseded_refs:
            state = "superseded"
        elif starts and at < starts:
            state = "upcoming"
        elif ends and at >= ends:
            state = "expired"
        else:
            state = "active"
        items.append(
            {
                **dict(row),
                **source_authority(row["source_type"]),
                "replaces": row["replaces"] if row["replaces"] in readable_refs else None,
                "title": titles[row["doc"]],
                "space_name": h.m["spaces"].get(row["space"], {}).get("name", row["space"]),
                "state": state,
            }
        )
    return snap, at, items


@app.get("/api/knowledge")
def get_knowledge(actor: str = "dual", as_of: str | None = None, release: str | None = None,
                  workspace: str | None = None):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            snap, at, items = _knowledge_items(h, db, actor, as_of, release, workspace)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"release": snap, "as_of": at, "items": items}


@app.get("/api/governance/health")
def get_governance_health(actor: str = "dual", workspace: str = "qinghe",
                          as_of: str | None = None, release: str | None = None):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        actor_info = h.m["actors"].get(actor, {})
        members = set(actor_info.get("member", []))
        owners = set(actor_info.get("owner", []))
        if workspace not in members or workspace not in h.m["spaces"]:
            raise HTTPException(status_code=403, detail="当前身份没有该项目的访问权限。")
        is_owner = workspace in owners
        try:
            snap, at, items = _knowledge_items(h, db, actor, as_of, release, workspace)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        active = [item for item in items if item["state"] == "active"]
        soon_cutoff = (datetime.fromisoformat(at) + timedelta(days=7)).isoformat(timespec="microseconds")
        expiring_soon = [
            {"ref": item["ref"], "title": item["title"], "ends": item["win_ends"]}
            for item in active if item["win_ends"] and at < item["win_ends"] <= soon_cutoff
        ]
        ticket_counts = {"conflict": 0, "supplement": 0, "outdated": 0, "change_request": 0}
        for row in db.execute("SELECT id,kind FROM tickets WHERE space=? AND status='open'", (workspace,)):
            kind = row["kind"]
            if kind == "outdated" and not is_owner:
                continue
            if kind != "outdated":
                refs = [
                    entry["ref"] for entry in db.execute(
                        "SELECT ref FROM ticket_evidence WHERE ticket=?", (row["id"],)
                    )
                ]
                if refs and len(_visible_refs(refs, h, actor, snap["seq"], workspace)) != len(refs):
                    continue
            bucket = "conflict" if kind == "confirm" else kind
            if bucket in ticket_counts:
                ticket_counts[bucket] += 1

        pending_candidates = 0
        for row in db.execute(
            "SELECT extraction FROM raw_candidates WHERE space=? AND state IN ('pending','approved')",
            (workspace,),
        ):
            if not is_owner and json.loads(row["extraction"]).get("signal") == "user_feedback":
                continue
            pending_candidates += 1

        run_total = escalated = 0
        durations, token_counts = [], []
        for row in db.execute("SELECT data FROM runs WHERE operation='ask' ORDER BY rowid DESC LIMIT 200"):
            payload = json.loads(row["data"])
            req = payload.get("request", {})
            res = payload.get("result", {})
            if res.get("space") != workspace and req.get("workspace") != workspace:
                continue
            run_total += 1
            if res.get("status") in ("conflict", "need_evidence", "clarify", "missing") or res.get("ticket"):
                escalated += 1
            events = payload.get("events") or []
            if events and isinstance(events[-1].get("elapsed_ms"), (int, float)):
                durations.append(events[-1]["elapsed_ms"])
            tokens_used = sum(
                (event.get("usage") or {}).get("total_tokens", 0)
                for event in events if event.get("step") == "model_output"
            )
            if tokens_used:
                token_counts.append(tokens_used)

        return {
            "workspace": workspace,
            "as_of": at,
            "release": snap,
            "active_rules": len(active),
            "team_rules": sum(1 for item in active if item["space"] == "team"),
            "project_rules": sum(1 for item in active if item["space"] == workspace),
            "upcoming_rules": sum(1 for item in items if item["state"] == "upcoming"),
            "expiring_soon": expiring_soon,
            "open_tickets": {"total": sum(ticket_counts.values()), **ticket_counts},
            "pending_candidates": pending_candidates,
            "recent_runs": {
                "total": run_total,
                "escalated": escalated,
                "avg_ms": round(sum(durations) / len(durations), 1) if durations else 0,
                "avg_tokens": round(sum(token_counts) / len(token_counts)) if token_counts else 0,
            },
        }


@app.get("/api/review/samples")
def get_review_samples():
    samples = []
    for filename, (default_ws, artifact_name) in SAMPLE_ARTIFACT_MAP.items():
        src_path = RAW_FIXTURES_DIR / filename
        art_path = RAW_STAGED_DIR / artifact_name
        if src_path.exists() and art_path.exists():
            text = src_path.read_text("utf-8-sig")
            staged = json.loads(art_path.read_text("utf-8"))
            samples.append(
                {
                    "name": filename,
                    "default_workspace": default_ws,
                    "artifact": artifact_name,
                    "content": text,
                    "claims_count": len(staged.get("claims", [])),
                    "claims": staged.get("claims", []),
                }
            )
    return {"samples": samples}


@app.get("/api/feishu/changes")
def get_feishu_changes(actor: str, workspace: str, change: int | None = None):
    with closing(_ensure_db()) as db:
        result = recent_changes(Harness(db), actor, workspace, change)
        if result is None:
            raise HTTPException(status_code=403, detail="当前没有该项目的访问权限。")
        return result


@app.post("/api/feishu/documents")
def post_feishu_document(req: FeishuBindRequest):
    client = FeishuClient(
        os.environ.get("FEISHU_APP_ID"),
        os.environ.get("FEISHU_APP_SECRET"),
        os.environ.get("FEISHU_USER_ACCESS_TOKEN"),
    )
    with closing(_ensure_db()) as db:
        try:
            result = bind(Harness(db), req.actor, req.workspace, req.url.strip(), client)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FeishuError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if result["status"] == "deny":
            raise HTTPException(status_code=403, detail="仅项目负责人可以绑定飞书文档。")
        return result


@app.post("/api/feishu/changes/{change}/stage")
def post_stage_feishu_change(change: int, req: FeishuStageRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            row = change_for_review(h, req.actor, change)
            if row is None or row["space"] != req.workspace:
                raise HTTPException(status_code=404, detail="当前项目中没有这条可读变更。")
            trace = stage_review(h, req.actor, row)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": trace["run_id"], "result": trace["result"]}


@app.get("/api/review/candidates")
def get_review_candidates(actor: str = "dual", workspace: str | None = None):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        trace = execute(db, h, "review_list", actor=actor, workspace=workspace or None)
        result = trace["result"]
        if result.get("status") == "deny":
            return {"candidates": [], "status": "deny"}
        owners = set(h.m["actors"].get(actor, {}).get("owner", []))
        rolled_back_refs = {
            row["ref"] for row in db.execute(
                "SELECT ref FROM knowledge_retirements WHERE reason='rollback'"
            )
        }
        candidates = []
        for item in result.get("candidates", []):
            full_text = _review_source_text(
                item, db, full=item["space"] in owners or item["imported_by"] == actor,
            )
            candidates.append(
                {
                    **item,
                    "space_name": h.m["spaces"].get(item["space"], {}).get("name", item["space"]),
                    "is_owner": item["space"] in owners,
                    "rolled_back": bool(item.get("published_ref") and item["published_ref"] in rolled_back_refs),
                    "full_text": full_text,
                }
            )
        return {"candidates": candidates, "status": "listed"}


@app.post("/api/review/stage-sample")
def post_stage_sample(req: StageSampleRequest):
    if req.sample_name not in SAMPLE_ARTIFACT_MAP:
        raise HTTPException(status_code=404, detail="未找到对应样例材料")
    _, artifact_name = SAMPLE_ARTIFACT_MAP[req.sample_name]
    source_path = RAW_FIXTURES_DIR / req.sample_name
    artifact_path = RAW_STAGED_DIR / artifact_name
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "review_import",
                actor=req.actor,
                workspace=req.workspace,
                source=source_path,
                artifact=artifact_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": trace["run_id"], "result": trace["result"], "events": trace["events"]}


@app.post("/api/review/stage-source")
def post_stage_source(req: StageSourceRequest, x_deepseek_key: str | None = Header(default=None)):
    filename = req.filename.strip()
    raw = req.content.encode("utf-8")
    if (
        not filename or Path(filename).name != filename or any(ch in filename for ch in '\\/:*?"<>|')
        or any(ord(ch) < 32 for ch in filename) or Path(filename).suffix.lower() not in {".txt", ".md"}
    ):
        raise HTTPException(status_code=400, detail="文件名必须为 TXT 或 Markdown 文件名。")
    if not req.content.strip() or len(raw) > MAX_FILE_BYTES:
        raise HTTPException(status_code=400, detail="请输入不超过 512 KiB 的 UTF-8 原文。")
    with closing(_ensure_db()) as db:
        h = Harness(db)
        if req.workspace not in h.m["actors"].get(req.actor, {}).get("member", []):
            raise HTTPException(status_code=403, detail="当前没有该项目操作权限。")
        key = _resolve_api_key(x_deepseek_key)
        if not key:
            raise HTTPException(status_code=400, detail="请先配置 DeepSeek 再抽取自定义材料。")
        try:
            with TemporaryDirectory() as directory:
                src = Path(directory) / filename
                src.write_bytes(raw)
                output = Path(directory) / "staged"
                projects = {id_: space["name"] for id_, space in h.m["spaces"].items()}
                with closing(ExtractionModel.connect(key)) as model:
                    report, = stage_sources([src], output, projects, model)
                if report["extraction_status"] == "partial" and not report["claims"]:
                    raise HTTPException(status_code=502, detail="模型未完成抽取，请检查密钥或稍后重试。")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    trace = h.review_import(req.actor, req.workspace, src, output / report["artifact"])
                    if trace["result"].get("candidates"):
                        db.execute(
                            "INSERT OR IGNORE INTO web_raw_sources VALUES(?,?,?)",
                            (req.workspace, report["sha256"], raw.decode("utf-8-sig")),
                        )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"run_id": trace["run_id"], "result": trace["result"], "events": trace["events"]}


@app.post("/api/review/approve")
def post_review_approve(req: ApproveCandidateRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "review_approve",
                actor=req.actor,
                candidate=req.candidate,
                family=req.family,
                effective_from=req.effective_from,
                rule_text=req.rule_text or None,
                rule_value=req.rule_value,
                project=req.project or None,
                replaces=req.replaces or None,
                amount=req.amount,
                unit=req.unit or None,
                operation=req.operation,
                conditions=req.conditions,
                source_type=req.source_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": trace["run_id"], "result": trace["result"], "events": trace["events"]}


@app.post("/api/review/publish")
def post_review_publish(req: PublishCandidateRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "review_publish",
                actor=req.actor,
                candidate=req.candidate,
                revision=req.revision,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"run_id": trace["run_id"], "result": trace["result"], "events": trace["events"]}


@app.post("/api/review/rollback")
def post_review_rollback(req: RollbackCandidateRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            trace = execute(
                db,
                h,
                "review_rollback",
                actor=req.actor,
                candidate=req.candidate,
                effective_from=req.effective_from or None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if trace["result"].get("status") == "deny":
            raise HTTPException(status_code=403, detail=trace["result"].get("answer", "当前没有该项目操作权限。"))
        return {"run_id": trace["run_id"], "result": trace["result"], "events": trace["events"]}


class FeedbackDecisionRequest(PublishCandidateRequest):
    decision: Literal["approve", "reject"]


@app.post("/api/review/feedback-decision")
def post_feedback_decision(req: FeedbackDecisionRequest):
    with closing(_ensure_db()) as db:
        h = Harness(db)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                result = decide_feishu_feedback(h, req.actor, req.candidate, req.revision, req.decision)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"result": result}


@app.get("/api/eval/summary")
def get_eval_summary():
    summaries = {}
    for key, archive_id in EVAL_ARCHIVES.items():
        path = ROOT / "runs" / archive_id / "summary.json"
        summaries[key] = json.loads(path.read_text("utf-8")) if path.is_file() else None
    return summaries


@app.get("/api/eval/archives/{archive_id}")
def get_eval_archive(archive_id: str):
    if archive_id in EVAL_ARCHIVES.values():
        path = ROOT / "runs" / archive_id / "summary.json"
        if path.is_file():
            return FileResponse(path, media_type="application/json")
    raise HTTPException(status_code=404, detail="评测归档不存在")


@app.post("/api/eval/compare")
def post_eval_compare(req: CompareRequest, x_deepseek_key: str | None = Header(default=None)):
    def compare(mode):
        try:
            run = post_ask(AskRequest(
                actor=req.actor,
                workspace=req.workspace,
                question=req.question,
                as_of=req.as_of,
                release=req.release,
                mode=mode,
            ), x_deepseek_key)
            return {"mode": mode, **run}
        except HTTPException as exc:
            return {"mode": mode, "error": exc.detail}
        except Exception:
            logging.getLogger(__name__).exception("Evaluation failed for mode %r", mode)
            return {"mode": mode, "error": "问答执行失败，请查看后端日志。"}

    return {"comparisons": list(_COMPARE_POOL.map(compare, dict.fromkeys(req.modes)))}


if FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")
