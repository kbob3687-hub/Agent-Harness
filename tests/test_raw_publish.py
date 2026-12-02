"""Cover project authorization and atomic publication of reviewed raw rules."""

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from agent_harness.harness import Harness, ROOT, execute


SOURCE = ROOT / "evaluation/fixtures/raw-ingest/巡展工作台产品说明.md"
ARTIFACT = ROOT / "runs/raw-ingest-dev-02/001-44c3eb698ec7.json"
DECISION = dict(
    family="kit", effective_from="2026-11-29T09:30:00+08:00", amount=360, unit="场", replaces="Q01#kit"
)
KIT_QUESTION = "普通场次的现场物料采购按现行规则每场上限多少？"


class RawPublishTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.harness = Harness(self.db)
        self.run_command("ingest")

    def run_command(self, command, **args):
        return execute(self.db, self.harness, command, **args)["result"]

    def draft(self):
        result = self.run_command(
            "review_import",
            actor="dual",
            workspace="qinghe",
            source=SOURCE,
            artifact=ARTIFACT,
        )
        return result["candidates"][0]

    def test_outdated_reports_merge_by_rule_and_close_when_replaced(self):
        def ask(actor="dual", workspace="qinghe", as_of="2026-11-22T10:00:00+08:00"):
            return execute(
                self.db,
                self.harness,
                "ask",
                actor=actor,
                workspace=workspace,
                question=KIT_QUESTION,
                as_of=as_of,
            )

        old = ask()
        self.assertEqual(old["result"]["amount"], 300)
        first = self.run_command(
            "feedback", actor="dual", run_id=old["run_id"], kind="outdated"
        )
        self.assertEqual(
            self.run_command(
                "feedback", actor="q_reader", run_id=old["run_id"], kind="outdated"
            )["status"],
            "deny",
        )
        self.run_command(
            "feedback",
            actor="dual",
            run_id=old["run_id"],
            kind="outdated",
            proposal="听说已经改成360元",
        )
        pending = ask(actor="q_reader")
        self.assertTrue(pending["result"]["outdated_feedback_pending"])
        self.assertEqual(pending["result"]["amount"], 300)
        self.assertNotIn("360", pending["result"]["answer"])
        self.assertEqual(pending["result"]["citations"], old["result"]["citations"])
        second = self.run_command(
            "feedback", actor="q_reader", run_id=pending["run_id"], kind="outdated"
        )
        self.assertEqual(first["ticket"], second["ticket"])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM outdated_feedback").fetchone()[0], 2
        )
        self.assertNotIn("outdated_feedback_pending", ask(workspace="yunfan")["result"])
        older = ask(as_of="2026-11-21T10:00:00+08:00")["result"]
        self.assertEqual(older["amount"], 300)
        self.assertNotIn("outdated_feedback_pending", older)
        self.assertEqual(
            self.run_command(
                "dismiss_outdated", actor="y_owner", ticket_id=first["ticket"]
            )["status"],
            "deny",
        )

        candidate = self.draft()
        approved = self.run_command(
            "review_approve", actor="q_owner", candidate=candidate, **DECISION
        )
        publication = self.run_command(
            "review_publish",
            actor="q_owner",
            candidate=candidate,
            revision=approved["revision"],
        )
        self.assertEqual(ask()["result"]["amount"], 300)
        self.assertNotIn("outdated_feedback_pending", ask()["result"])
        current = ask(as_of=DECISION["effective_from"])["result"]
        self.assertEqual(current["amount"], 360)
        self.assertIn(publication["ref"], current["citations"])
        self.assertNotIn("outdated_feedback_pending", current)
        self.assertEqual(
            self.run_command(
                "feedback", actor="dual", run_id=old["run_id"], kind="outdated"
            )["status"],
            "ticket_closed",
        )

    def test_editor_and_publisher_must_own_the_project(self):
        candidate = self.draft()
        self.assertEqual(self.draft(), candidate)
        self.assertEqual(
            self.run_command(
                "review_list",
                actor="y_owner",
                workspace="qinghe",
            )["status"],
            "deny",
        )
        denied = self.run_command(
            "review_approve", actor="dual", candidate=candidate, **DECISION
        )
        self.assertEqual(denied["status"], "deny")
        with self.assertRaisesRegex(ValueError, "先完成 Owner 审核"):
            self.run_command(
                "review_publish", actor="q_owner", candidate=candidate, revision=0
            )
        self.run_command(
            "review_approve", actor="q_owner", candidate=candidate, **DECISION
        )
        denied = self.run_command(
            "review_publish", actor="y_owner", candidate=candidate, revision=1
        )
        self.assertEqual(denied["status"], "deny")
        self.assertIsNone(
            self.db.execute("SELECT 1 FROM releases WHERE name LIKE 'H%'").fetchone()
        )

    def test_tampered_excerpt_is_rejected(self):
        original = json.loads(ARTIFACT.read_text("utf-8"))
        original["claims"][0]["end"] += 1
        with TemporaryDirectory() as temp:
            artifact = Path(temp) / "invalid.json"
            artifact.write_text(json.dumps(original, ensure_ascii=False), "utf-8")
            with self.assertRaisesRegex(ValueError, "位置或摘录"):
                self.run_command(
                    "review_import",
                    actor="dual",
                    workspace="qinghe",
                    source=SOURCE,
                    artifact=artifact,
                )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM raw_candidates").fetchone()[0], 0
        )

    def test_index_error_rolls_back_and_retry_is_idempotent(self):
        candidate = self.draft()
        approval = self.run_command(
            "review_approve", actor="q_owner", candidate=candidate, **DECISION
        )
        self.assertEqual(approval["replaces"], "Q01#kit")
        original_index_size = self.db.execute("SELECT count(*) FROM search").fetchone()[
            0
        ]
        self.db.execute(
            """CREATE TRIGGER fail_review_index BEFORE INSERT ON rule_windows
               WHEN NEW.ref LIKE 'U%' BEGIN SELECT RAISE(ABORT,'test rollback'); END"""
        )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test rollback"):
            self.run_command(
                "review_publish", actor="q_owner", candidate=candidate, revision=1
            )
        self.assertIsNone(
            self.db.execute("SELECT 1 FROM releases WHERE name LIKE 'H%'").fetchone()
        )
        self.assertIsNone(
            self.db.execute("SELECT 1 FROM chunks WHERE ref LIKE 'U%'").fetchone()
        )
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM search").fetchone()[0],
            original_index_size,
        )
        self.assertEqual(
            self.db.execute("SELECT state FROM raw_candidates").fetchone()[0],
            "approved",
        )
        self.db.execute("DROP TRIGGER fail_review_index")
        first = self.run_command(
            "review_publish", actor="q_owner", candidate=candidate, revision=1
        )
        second = self.run_command(
            "review_publish", actor="q_owner", candidate=candidate, revision=1
        )
        self.assertEqual(first, second)
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM search").fetchone()[0],
            original_index_size + 1,
        )
