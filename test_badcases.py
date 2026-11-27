"""Regression checks for the D04, D12, D13 and D14 development failures."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from harness import ROOT, Harness, execute
from model_client import ChatModel


AS_OF = "2026-11-22T10:00:00+08:00"


def ask(harness, question, **kwargs):
    params = {"actor": "dual", "workspace": None, "release": "R0", "as_of": AS_OF}
    return execute(
        harness.db, harness, "ask", **{**params, **kwargs, "question": question}
    )


class BadCaseTests(unittest.TestCase):
    def test_clarification_and_switch_resume_only_same_actor_intent(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "replay.db"
            with closing(sqlite3.connect(path)) as db:
                harness = Harness(db)
                execute(db, harness, "ingest")
                clarify = ask(harness, "正式驻场员工午餐每天报多少？")
                self.assertEqual(clarify["result"]["status"], "clarify")
            with closing(sqlite3.connect(path)) as db:
                harness = Harness(db)
                foreign = ask(
                    harness, "云帆。", actor="y_reader", continue_from=clarify["run_id"]
                )
                self.assertEqual(foreign["result"]["status"], "clarify")
                unbound = ask(harness, "云帆。")
                self.assertEqual(unbound["result"]["status"], "clarify")
                resumed = ask(harness, "云帆。", continue_from=clarify["run_id"])
                self.assertEqual(resumed["result"]["amount"], 50)
                self.assertEqual(resumed["result"]["citations"], ["Y01#meal"])
                first_ride = ask(harness, "青禾收场打车每车上限？")
                switched = ask(
                    harness, "换到云帆呢？", continue_from=first_ride["run_id"]
                )
                self.assertEqual(switched["result"]["amount"], 100)
                self.assertEqual(switched["result"]["citations"], ["Y01#ride"])

    def test_special_audience_search_and_deduplicated_supplement_on_legacy_db(self):
        with closing(sqlite3.connect(":memory:")) as db:
            legacy_schema = (
                (ROOT / "schema.sql")
                .read_text("utf-8")
                .replace(",\n  kind TEXT NOT NULL DEFAULT 'change_request'", "")
            )
            db.executescript(legacy_schema)
            db.execute(
                "CREATE UNIQUE INDEX open_proposal ON tickets(space,family,proposal) WHERE status='open'"
            )
            db.execute(
                "INSERT INTO tickets(space,family,proposal,owner) VALUES(?,?,?,?)",
                ("qinghe", "meal", "核实志愿者适用的正式驻场员工午餐规则", "林岚"),
            )
            db.commit()
            harness = Harness(db)
            execute(db, harness, "ingest")
            params = {"actor": "q_reader", "workspace": "qinghe"}
            question = "我是青禾当天来帮忙的志愿者，午餐封顶也能报40吗？"
            first = ask(harness, question, **params)
            repeated = ask(harness, question, **params)
            result = first["result"]
            self.assertEqual(result["status"], "need_evidence")
            self.assertEqual(result["citations"], ["Q02#meal"])
            self.assertNotIn("amount", result)
            self.assertEqual(result["ticket"], repeated["result"]["ticket"])
            self.assertEqual(result["owner"], "林岚")
            retry = [event for event in first["events"] if event.get("scope_retry")]
            self.assertEqual(len(retry), 1)
            self.assertTrue(
                all(
                    row["space"] in ("qinghe", "team") for row in retry[0]["candidates"]
                )
            )
            self.assertEqual(
                [
                    tuple(row)
                    for row in db.execute("SELECT kind, owner FROM tickets ORDER BY id")
                ],
                [("change_request", "林岚"), ("supplement", "林岚")],
            )

    def test_baseline_retries_malformed_json_once_with_same_evidence(self):
        question = "我也负责云帆，不过这次只问青禾：正式驻场午餐一天封顶多少？"
        malformed = '{"status":"answer","answer":"40 元",amount:40}'
        valid = '{"status":"answer","answer":"40 元/人/日","amount":40,"unit":"人/日","citations":["Q02#meal"]}'
        for second_reply in (valid, malformed):
            with (
                self.subTest(second_reply=second_reply),
                closing(sqlite3.connect(":memory:")) as db,
            ):
                client = Mock()
                client.chat.completions.create.side_effect = [
                    SimpleNamespace(
                        id=f"response-{attempt}",
                        model="test-model",
                        usage=None,
                        choices=[
                            SimpleNamespace(
                                message=SimpleNamespace(content=content),
                                finish_reason="stop",
                            )
                        ],
                    )
                    for attempt, content in enumerate((malformed, second_reply), 1)
                ]
                harness = Harness(
                    db, model=ChatModel(client, RuntimeError, "test-model")
                )
                execute(db, harness, "ingest")
                trace = ask(harness, question, mode="rag", workspace="qinghe")
                self.assertEqual(trace["model_calls"], 2)
                inputs = [
                    event for event in trace["events"] if event["step"] == "model_input"
                ]
                self.assertEqual(inputs[0]["evidence_ids"], inputs[1]["evidence_ids"])
                self.assertEqual(
                    trace["result"]["status"],
                    "answer" if second_reply == valid else "model_error",
                )
                self.assertEqual(
                    [
                        event["content"]
                        for event in trace["events"]
                        if event["step"] == "model_output"
                    ],
                    [malformed, second_reply],
                )


if __name__ == "__main__":
    unittest.main()
