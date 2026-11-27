"""Exercise the default route with deterministic fast and tool responses."""

from contextlib import closing
import sqlite3
import unittest

from agent_harness.harness import Harness, execute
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
            return execute(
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

    def test_no_fast_request_when_project_is_denied(self):
        model = Model(reply())
        trace = self.ask(model, "只查云帆的采购上限。")
        self.assertEqual(trace["result"]["status"], "deny")
        self.assertEqual(model.fast_calls, 0)
