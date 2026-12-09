"""Check model tool requests cannot bypass scope, budget or selected writes."""

from contextlib import closing
import json
import sqlite3
import unittest

from agent_harness.harness import Harness, execute


def call(id, tool, **args):
    return {
        "id": id,
        "type": "function",
        "function": {"name": tool, "arguments": json.dumps(args)},
    }


class FakeModel:
    def __init__(self, *turns):
        self.turns = iter(turns)

    def next_turn(self, trace, messages, evidence_ids, tools_enabled):
        turn = next(self.turns)
        return (None, turn, None) if isinstance(turn, list) else (turn, [], None)


class ToolAgentTests(unittest.TestCase):
    def test_failed_audit_insert_rolls_back_ticket_and_evidence_in_autocommit(self):
        model = FakeModel(
            [call("1", "read_clause_context", ref="Q01#venue")],
            [call("2", "submit_feedback", ref="Q01#venue")],
            {"status": "need_evidence", "topic_ref": "Q01#venue", "answer": "缺少专项依据。",
             "citations": ["Q01#venue"], "quotes": [{"ref": "Q01#venue", "quote": "运营主管"}]},
        )
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            harness = Harness(db, model=model)
            execute(db, harness, "ingest")
            db.execute("""CREATE TEMP TRIGGER fail_audit BEFORE INSERT ON runs
                          WHEN NEW.operation='ask' AND EXISTS (
                              SELECT 1 FROM tickets t JOIN ticket_evidence e ON t.id=e.ticket
                              WHERE t.kind='supplement' AND e.ref='Q01#venue')
                          BEGIN SELECT RAISE(ABORT, 'audit insert failed'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "audit insert failed"):
                execute(db, harness, "ask", actor="q_reader", workspace="qinghe", question="青禾场地可退押金找谁批？",
                        as_of="2026-11-22T10:00:00+08:00", mode="tool_agent")
            self.assertFalse(db.in_transaction)
            self.assertIsNone(db.execute("SELECT id FROM tickets").fetchone())
            self.assertIsNone(db.execute("SELECT ref FROM ticket_evidence").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM runs WHERE operation='ask'").fetchone())

    def run_case(self, model, action, question="青禾场地可退押金找谁批？"):
        with closing(sqlite3.connect(":memory:")) as db:
            harness = Harness(db, model=model)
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
                mode="tool_agent",
            )
            action(trace, db)

    def test_ref_denied_and_batch_cannot_exceed_budget(self):
        model = FakeModel(
            [
                call("1", "read_clause_context", ref="Y01#venue"),
                call("2", "read_clause_context", ref="Q07#audit"),
                call("3", "read_clause_context", ref="Q06#kit"),
                call("4", "read_clause_context", ref="Q01#venue"),
            ],
            {"status": "need_evidence", "answer": "缺少证据", "citations": []},
            {"status": "need_evidence", "answer": "缺少证据", "citations": []},
            {"status": "need_evidence", "answer": "缺少证据", "citations": []},
        )

        def check(trace, db):
            events = trace["events"]
            steps = [e for e in events if e["step"] == "tool_step"]
            self.assertEqual(len(steps), 3)
            self.assertTrue(
                all(e["result"] == {"error": "not_available_in_scope"} for e in steps)
            )
            rejected = [e for e in events if e["step"] == "tool_rejected"]
            self.assertEqual([e["call_id"] for e in rejected], ["4"])
            self.assertEqual(trace["result"]["citations"], [])
            self.assertEqual(
                db.execute("SELECT count(*) FROM tickets").fetchone()[0], 0
            )

        self.run_case(model, check)

    def test_proposal_writes_only_at_validated_need_evidence(self):
        setup = [
            [call("1", "read_clause_context", ref="Q01#venue")],
            [call("2", "submit_feedback", ref="Q01#venue")],
        ]
        for status in ("need_evidence", "answer"):
            with self.subTest(status=status):
                model = FakeModel(
                    *setup,
                    {
                        "status": status,
                        "topic_ref": "Q01#venue",
                        "answer": "现有条款只给运营主管。",
                        "citations": ["Q01#venue"],
                        "quotes": [{"ref": "Q01#venue", "quote": "运营主管"}],
                    },
                )

                def check(trace, db):
                    result = trace["result"]
                    self.assertEqual(result["status"], status)
                    tickets = db.execute("SELECT id,owner,kind FROM tickets").fetchall()
                    if status == "need_evidence":
                        self.assertEqual(
                            [tuple(row) for row in tickets],
                            [(result["ticket"], "林岚", "supplement")],
                        )
                        self.assertEqual(
                            db.execute("SELECT ref FROM ticket_evidence").fetchone()[0],
                            "Q01#venue",
                        )
                    else:
                        self.assertEqual(tickets, [])

                self.run_case(model, check)

    def test_explicit_feedback_request_can_get_a_single_reminder(self):
        answer = {
            "status": "need_evidence",
            "topic_ref": "Q01#venue",
            "answer": "缺少专项依据。",
            "citations": ["Q01#venue"],
        }
        model = FakeModel(
            [call("1", "read_clause_context", ref="Q01#venue")],
            answer,
            [call("2", "submit_feedback", ref="Q01#venue")],
            answer,
        )

        def check(trace, db):
            reminders = [
                e for e in trace["events"] if e["step"] == "feedback_requested_retry"
            ]
            self.assertEqual(len(reminders), 1)
            self.assertEqual(trace["result"]["owner"], "林岚")
            self.assertEqual(
                db.execute("SELECT count(*) FROM tickets").fetchone()[0], 1
            )

        self.run_case(model, check, "青禾专项审批依据是什么？查不到请登记补证。")

    def test_citation_retry_identifies_which_evidence_must_be_opened(self):
        valid = {
            "status": "answer",
            "topic_ref": "Q01#venue",
            "answer": "由运营主管审批。",
            "citations": ["Q01#venue"],
            "quotes": [{"ref": "Q01#venue", "quote": "由运营主管审批"}],
        }
        model = FakeModel(
            [call("1", "read_clause_context", ref="Q01#venue")],
            {**valid, "citations": ["Q01#venue", "Q01#kit"]},
            valid,
        )

        def check(trace, db):
            retry, = [event for event in trace["events"] if event["step"] == "citation_retry"]
            self.assertEqual(retry["unread_refs"], ["Q01#kit"])
            self.assertEqual(retry["read_refs"], ["Q01#venue"])
            self.assertEqual(trace["result"]["status"], "answer")
            self.assertEqual(trace["result"]["citations"], ["Q01#venue"])

        self.run_case(model, check)
