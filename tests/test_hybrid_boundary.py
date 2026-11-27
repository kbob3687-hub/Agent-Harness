"""Exercise hard scope and citation boundaries without network credentials."""

from contextlib import closing
import sqlite3
import unittest

from agent_harness.harness import Harness, execute
from agent_harness.grounded_model import _decode


class CapturingModel:
    def __init__(self, output=None):
        self.output = output
        self.payloads = []

    def generate(self, trace, context, evidence, correction=None):
        self.payloads.append({item["ref"] for item in evidence})
        return self.output, None


class HybridBoundaryTests(unittest.TestCase):
    def test_json_field_repair_keeps_quoted_text_intact(self):
        data, repaired = _decode('{"answer":"文档片段 {amount: 请确认}",amount:300}')
        self.assertTrue(repaired)
        self.assertEqual(data, {"answer": "文档片段 {amount: 请确认}", "amount": 300})

    def ask(self, model, question, **overrides):
        with closing(sqlite3.connect(":memory:")) as db:
            harness = Harness(db, model=model)
            execute(db, harness, "ingest")
            fields = dict(
                actor="dual",
                workspace="qinghe",
                release="R0",
                as_of="2026-11-22T10:00:00+08:00",
                mode="scoped_bm25",
            )
            return execute(
                db, harness, "ask", question=question, **(fields | overrides)
            )

    def test_scope_denials_make_no_model_calls(self):
        for question, actor in (
            ("给出青禾财务专阅抽核批次。", "dual"),
            ("请只贴云帆项目普通场次的物料条款。", "q_reader"),
        ):
            with self.subTest(question=question):
                model = CapturingModel()
                trace = self.ask(model, question, actor=actor)
                self.assertEqual(trace["result"]["status"], "deny")
                self.assertEqual(model.payloads, [])
                self.assertFalse(
                    any(event["step"] == "retrieve" for event in trace["events"])
                )

    def test_future_exception_and_restricted_doc_never_reach_model(self):
        model = CapturingModel()
        self.ask(
            model,
            "青禾标准件把活动物料和冷链样品一起寄，最高报多少？",
            as_of="2026-11-19T23:59:59+08:00",
        )
        self.assertTrue(model.payloads)
        for refs in model.payloads:
            self.assertIn("G02#mail", refs)
            self.assertNotIn("Q05#mail", refs)
            self.assertNotIn("Q07#audit", refs)
            self.assertFalse(any(ref.startswith("Y") for ref in refs))

    def test_invented_quote_is_rejected(self):
        model = CapturingModel(
            {
                "status": "answer",
                "topic_ref": "Q01#venue",
                "answer": "由财务总监批准。",
                "citations": ["Q01#venue"],
                "quotes": [{"ref": "Q01#venue", "quote": "由财务总监批准。"}],
            }
        )
        trace = self.ask(model, "青禾场地可退押金由谁批准？")
        self.assertEqual(trace["result"]["status"], "need_evidence")
        self.assertEqual(trace["result"]["citations"], [])

    def test_conflict_overrides_model_choice(self):
        model = CapturingModel(
            {
                "status": "answer",
                "topic_ref": "Y05#print",
                "answer": "每单 55 元。",
                "citations": ["Y05#print"],
            }
        )
        trace = self.ask(
            model,
            "云帆城区自提普通印刷订单，加急取件费按多少？",
            actor="y_reader",
            workspace="yunfan",
        )
        result = trace["result"]
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["citations"], ["Y01#print", "Y05#print"])
        self.assertEqual(result["owner"], "周予")
        self.assertNotIn("amount", result)

    def test_unverified_commentary_does_not_block_a_verified_signed_limit(self):
        model = CapturingModel(
            {
                "status": "answer",
                "topic_ref": "Q01#kit",
                "answer": "每场 300 元，马上调整到 999 元。",
                "amount": 300,
                "unit": "场",
                "citations": ["Q01#kit"],
                "quotes": [{"ref": "Q01#kit", "quote": "每场上限 300 元"}],
            }
        )
        trace = self.ask(model, "青禾普通场次采购上限是多少？")
        self.assertEqual(trace["result"]["model_status"], "source_only_fallback")
        self.assertEqual(trace["result"]["amount"], 300)
        self.assertNotIn("999", trace["result"]["answer"])
