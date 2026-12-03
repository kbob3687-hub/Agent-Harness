from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from agent_harness.harness import Harness
from agent_harness.hybrid import _pool
from agent_harness import web_api
from agent_harness.web_api import _bind_request_actor, _enrich_citations, app, get_knowledge


class ReadScopeTests(unittest.TestCase):
    def test_timeline_details_and_active_pool_share_allowlist(self):
        at = "2026-11-22T10:00:00+08:00"
        with closing(sqlite3.connect(":memory:")) as db:
            h = Harness(db)
            h.ingest()
            snap = h._release("R0")
            docs = [(row["ref"], row["doc"]) for row in db.execute("SELECT ref, doc FROM chunks")]
            protected = "Q07#audit"
            for actor in ("q_reader", "dual"):
                with self.subTest(actor=actor):
                    db.execute("DELETE FROM readers WHERE doc='Q07'")
                    if actor == "dual":
                        db.execute("INSERT INTO readers VALUES ('Q07', 'dual')")
                    db.commit()
                    pool, _, _ = _pool(h, actor, snap, "qinghe", at)
                    details = _enrich_citations([ref for ref, _ in docs], h, db, actor, "R0", "qinghe")
                    with patch("agent_harness.web_api._ensure_db", return_value=db), patch(
                        "agent_harness.web_api.closing", side_effect=nullcontext
                    ):
                        timeline = get_knowledge(actor, at, "R0", "qinghe")["items"]
                    for items in (pool, details, timeline):
                        self.assertEqual(protected in {item["ref"] for item in items}, actor == "dual")
                    self.assertEqual({row["ref"] for row in details}, {row["ref"] for row in timeline})
                    group, _, _ = _pool(h, actor, snap, "qinghe", at, {protected, "Q01#venue"})
                    self.assertEqual([item["ref"] for item in group], ["Q01#venue"])


class RequestIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_verified_identity_cannot_switch_actor(self):
        def request(query, headers=()):
            return Request(dict(type="http", method="GET", path="/api/knowledge",
                                query_string=query, headers=list(headers), server=("localhost", 80)))

        with patch.dict("os.environ", {"AGENT_HARNESS_ACTOR_TOKENS": '{"reader":"test-token"}'}):
            headers = [(b"authorization", b"Bearer test-token")]
            valid = request(b"actor=reader", headers)
            await _bind_request_actor(valid)
            self.assertEqual(valid.state.actor, "reader")
            for invalid, status in ((request(b"actor=owner", headers), 403),
                                    (request(b"", headers), 403), (request(b"actor=reader"), 401)):
                with self.assertRaises(HTTPException) as error:
                    await _bind_request_actor(invalid)
                self.assertEqual(error.exception.status_code, status)

    def test_stream_and_timeline_enforce_same_actor(self):
        with patch.dict("os.environ", {"AGENT_HARNESS_ACTOR_TOKENS": '{"reader":"test-token"}'}), TestClient(app) as client:
            headers = {"Authorization": "Bearer test-token"}
            self.assertEqual(client.get("/api/knowledge", params={"actor": "owner"}, headers=headers).status_code, 403)
            self.assertEqual(client.post("/api/ask/stream", json={"actor": "owner", "question": "查看条款"},
                                         headers=headers).status_code, 403)


class GovernanceHealthAndRollbackTests(unittest.TestCase):
    def test_governance_health_respects_membership_and_owner_visibility(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "health.sqlite"
            with patch.object(web_api, "DB_PATH", db_path), TestClient(app) as client:
                ask = client.post("/api/ask", json={
                    "actor": "q_reader",
                    "workspace": "qinghe",
                    "as_of": "2026-11-22T10:00:00+08:00",
                    "mode": "template",
                    "question": "青禾普通场次的现场物料采购按现行规则每场上限多少？",
                })
                self.assertEqual(ask.status_code, 200)
                run_id = ask.json()["run_id"]
                fb = client.post("/api/feedback", json={
                    "actor": "q_reader",
                    "run_id": run_id,
                    "kind": "outdated",
                    "proposal": "上限改为 360 元",
                })
                self.assertEqual(fb.status_code, 200)

                # Cross-project actor is denied health view for qinghe.
                denied = client.get("/api/governance/health", params={"actor": "y_reader", "workspace": "qinghe"})
                self.assertEqual(denied.status_code, 403)

                # Member sees active rules and runs, but not owner-only outdated tickets.
                reader = client.get("/api/governance/health", params={
                    "actor": "q_reader",
                    "workspace": "qinghe",
                    "as_of": "2026-11-22T10:00:00+08:00",
                })
                self.assertEqual(reader.status_code, 200)
                reader_data = reader.json()
                self.assertGreater(reader_data["active_rules"], 0)
                self.assertGreater(reader_data["team_rules"], 0)
                self.assertGreater(reader_data["project_rules"], 0)
                self.assertEqual(reader_data["open_tickets"]["outdated"], 0)
                self.assertEqual(reader_data["recent_runs"]["total"], 1)

                # Owner sees the outdated ticket count.
                owner = client.get("/api/governance/health", params={
                    "actor": "q_owner",
                    "workspace": "qinghe",
                    "as_of": "2026-11-22T10:00:00+08:00",
                })
                self.assertEqual(owner.status_code, 200)
                self.assertEqual(owner.json()["open_tickets"]["outdated"], 1)

                # Enforced actor token binding on /api/governance/health.
                with patch.dict("os.environ", {"AGENT_HARNESS_ACTOR_TOKENS": '{"q_reader":"tok-q"}'}):
                    self.assertEqual(
                        client.get("/api/governance/health", params={"actor": "q_owner", "workspace": "qinghe"},
                                   headers={"Authorization": "Bearer tok-q"}).status_code,
                        403,
                    )
                    self.assertEqual(
                        client.get("/api/governance/health", params={"actor": "q_reader", "workspace": "qinghe"},
                                   headers={"Authorization": "Bearer tok-q"}).status_code,
                        200,
                    )

    def test_review_rollback_restores_previous_rule_and_preserves_history(self):
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rollback.sqlite"
            with patch.object(web_api, "DB_PATH", db_path), TestClient(app) as client:
                staged = client.post("/api/review/stage-sample", json={
                    "actor": "q_owner",
                    "workspace": "qinghe",
                    "sample_name": "巡展工作台产品说明.md",
                })
                self.assertEqual(staged.status_code, 200)
                candidate = staged.json()["result"]["candidates"][0]
                approved = client.post("/api/review/approve", json={
                    "actor": "q_owner",
                    "candidate": candidate,
                    "family": "kit",
                    "effective_from": "2026-11-29T09:30:00+08:00",
                    "amount": 360,
                    "unit": "场",
                    "rule_text": "青禾普通场次的现场物料采购，每场上限 360 元。",
                    "replaces": "Q01#kit",
                    "operation": "replace",
                    "source_type": "sop",
                })
                self.assertEqual(approved.status_code, 200)
                revision = approved.json()["result"]["revision"]
                published = client.post("/api/review/publish", json={
                    "actor": "q_owner",
                    "candidate": candidate,
                    "revision": revision,
                })
                self.assertEqual(published.status_code, 200)
                pub_release = published.json()["result"]["release"]

                question = "青禾普通场次的现场物料采购按现行规则每场上限多少？"
                ask_payload = {
                    "actor": "dual",
                    "workspace": "qinghe",
                    "as_of": "2026-11-29T10:00:00+08:00",
                    "mode": "template",
                    "question": question,
                }
                self.assertEqual(client.post("/api/ask", json=ask_payload).json()["result"]["amount"], 360)

                # Non-owner cannot roll back a published rule.
                self.assertEqual(
                    client.post("/api/review/rollback", json={
                        "actor": "q_reader",
                        "candidate": candidate,
                        "effective_from": "2026-11-29T10:00:00+08:00",
                    }).status_code,
                    403,
                )

                # Owner rolls back at 10:00 -> creates RB release restoring 300 while H release remains replayable.
                rb = client.post("/api/review/rollback", json={
                    "actor": "q_owner",
                    "candidate": candidate,
                    "effective_from": "2026-11-29T10:00:00+08:00",
                })
                self.assertEqual(rb.status_code, 200)
                rb_result = rb.json()["result"]
                self.assertEqual(rb_result["status"], "rolled_back")
                self.assertEqual(rb_result["release"], f"RB{candidate}")
                self.assertEqual(rb_result["restored_ref"], f"RB{candidate}#kit")

                # Before rollback effective time, 360 still applies; at/after 10:00, 300 is restored.
                before_rb = client.post("/api/ask", json={**ask_payload, "as_of": "2026-11-29T09:45:00+08:00"})
                self.assertEqual(before_rb.json()["result"]["amount"], 360)
                after_rb = client.post("/api/ask", json=ask_payload)
                self.assertEqual(after_rb.json()["result"]["amount"], 300)
                self.assertEqual(after_rb.json()["result"]["citations"], [f"RB{candidate}#kit"])

                # Historical snapshot H{candidate} stays immutable and replayable.
                hist = client.post("/api/ask", json={**ask_payload, "release": pub_release})
                self.assertEqual(hist.json()["result"]["amount"], 360)

                # Candidate list marks rolled_back=True, and duplicate rollback is rejected.
                listed = client.get("/api/review/candidates", params={"actor": "q_owner", "workspace": "qinghe"})
                target = next(c for c in listed.json()["candidates"] if c["id"] == candidate)
                self.assertTrue(target["rolled_back"])
                dup = client.post("/api/review/rollback", json={"actor": "q_owner", "candidate": candidate})
                self.assertEqual(dup.status_code, 400)
