from contextlib import closing, nullcontext
import sqlite3
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from agent_harness.harness import Harness
from agent_harness.hybrid import _pool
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
