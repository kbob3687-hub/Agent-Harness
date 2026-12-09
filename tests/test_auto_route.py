"""Exercise the default route with deterministic fast and tool responses."""

from contextlib import closing
import json
import sqlite3
import unittest

from agent_harness.harness import Harness, encode, execute
from tests.test_tool_agent import FakeModel, call


class Embeddings:
    name = "test"

    def scores(self, query, bodies):
        return [0.0] * len(bodies)


class Model(FakeModel):
    def __init__(self, fast, *turns):
        super().__init__(*turns)
        self.fast = fast
        self.fast_calls = 0

    def generate(self, trace, context, evidence):
        self.fast_calls += 1
        return self.fast, None


def reply(status="answer"):
    return {
        "status": status,
        "topic_ref": "Q01#venue",
        "answer": "运营主管审批。",
        "citations": ["Q01#venue"],
        "quotes": [{"ref": "Q01#venue", "quote": "运营主管"}],
    }


class AutoRouteTests(unittest.TestCase):
    def ask(self, model, question="青禾场地可退押金找谁批？"):
        with closing(sqlite3.connect(":memory:")) as db:
            harness = Harness(db, model=model, embedder=Embeddings())
            execute(db, harness, "ingest")
            trace = execute(
                db,
                harness,
                "ask",
                actor="q_reader",
                workspace="qinghe",
                question=question,
                as_of="2026-11-22T10:00:00+08:00",
                release="R0",
                mode="auto",
            )
            saved = db.execute("SELECT data FROM runs WHERE id=?", (trace["run_id"],)).fetchone()
            self.assertEqual(saved["data"], encode(trace))
            return trace

    def test_verified_answer_stops_on_first_request(self):
        model = Model(reply())
        trace = self.ask(model)
        self.assertEqual(model.fast_calls, 1)
        self.assertEqual(trace["result"]["status"], "answer")
        self.assertFalse(any(e["step"] == "tool_step" for e in trace["events"]))
        self.assertEqual(
            next(e["path"] for e in trace["events"] if e["step"] == "auto_route"),
            "fast",
        )

    def test_verified_answer_keeps_citation_and_adds_pending_notice(self):
        model = Model(reply())
        with closing(sqlite3.connect(":memory:")) as db:
            harness = Harness(db, model=model, embedder=Embeddings())
            execute(db, harness, "ingest")
            query = dict(
                actor="q_reader",
                workspace="qinghe",
                question="青禾场地可退押金找谁批？",
                as_of="2026-11-22T10:00:00+08:00",
                mode="auto",
            )
            first = execute(db, harness, "ask", **query)
            execute(
                db,
                harness,
                "feedback",
                actor=query["actor"],
                run_id=first["run_id"],
                kind="outdated",
                proposal="听说改成财务审批",
            )
            second = execute(db, harness, "ask", **query)
        self.assertTrue(second["result"]["outdated_feedback_pending"])
        self.assertEqual(second["result"]["citations"], ["Q01#venue"])
        self.assertNotIn("财务审批", second["result"]["answer"])
        self.assertEqual(model.fast_calls, 2)

    def test_evidence_gap_continues_within_same_run(self):
        model = Model(
            reply("need_evidence"),
            [call("1", "read_clause_context", ref="Q01#venue")],
            reply(),
        )
        trace = self.ask(model)
        route = next(e for e in trace["events"] if e["step"] == "auto_route")
        self.assertEqual(
            (route["path"], route["reason"]), ("tool_agent", "evidence_gap")
        )
        self.assertEqual(model.fast_calls, 1)
        self.assertEqual(trace["result"]["citations"], ["Q01#venue"])

    def test_handoff_uses_only_full_evidence_sent_to_first_pass(self):
        class HandoffModel(Model):
            def generate(self, trace, context, evidence):
                self.first_evidence = evidence
                return super().generate(trace, context, evidence)

            def next_turn(self, trace, messages, evidence_ids, tools_enabled):
                self.payload = json.loads(messages[1]["content"])
                return super().next_turn(trace, messages, evidence_ids, tools_enabled)

        model = HandoffModel(reply("need_evidence"), reply())
        trace = self.ask(model)
        self.assertEqual(model.payload["evidence"], model.first_evidence)
        refs = {item["ref"] for item in model.first_evidence}
        self.assertIn("Q01#venue", refs)
        self.assertNotIn("Q07#audit", refs)
        self.assertFalse(any(ref.startswith("Y") for ref in refs))
        self.assertEqual(trace["result"]["citations"], ["Q01#venue"])
        self.assertFalse(any(event["step"] == "tool_step" for event in trace["events"]))

    def test_handoff_rejects_protected_citation_and_invented_quote(self):
        for ref, quote in (("Q07#audit", "运营主管"), ("Q01#venue", "虚构人员")):
            with self.subTest(ref=ref):
                invalid = dict(reply(), topic_ref=ref, citations=[ref], quotes=[dict(ref=ref, quote=quote)])
                model = Model(reply("need_evidence"), *([invalid] * 4))
                trace = self.ask(model)
                self.assertEqual(trace["result"]["status"], "need_evidence")
                self.assertEqual(trace["result"]["citations"], [])

    def test_provider_failure_does_not_start_another_retry_loop(self):
        class FailedModel(Model):
            def generate(self, trace, context, evidence):
                return None, "provider_error"

        trace = self.ask(FailedModel(None))
        self.assertEqual(trace["result"]["model_status"], "provider_error")
        self.assertEqual(trace["result"]["status"], "need_evidence")

    def test_no_fast_request_when_project_is_denied(self):
        model = Model(reply())
        trace = self.ask(model, "只查云帆的采购上限。")
        self.assertEqual(trace["result"]["status"], "deny")
        self.assertEqual(model.fast_calls, 0)
