import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent_harness.grounded_model import GroundedChatModel, REVIEW_PROMPT
from agent_harness.hybrid import _retrieve
from agent_harness.harness import Harness, execute
from agent_harness.tool_agent import ToolCallingChatModel


AT = "2026-11-30T10:00:00+08:00"
RULES = {"A1": "交接歧管必须佩戴徽章。", "A2": "交接歧管禁止佩戴徽章。"}
MINUTES = "歧管已完成压力复测。会上有人提议周四开始交接，尚待确认。"


class Model:
    structured_claims = True

    def __init__(self, first, final=None):
        self.first, self.final = first, final

    def generate(self, trace, context, evidence, correction=None):
        return self.first, None

    def next_turn(self, trace, messages, evidence_ids, tools_enabled):
        if self.final is None:
            return None, [], "provider_error"
        return self.final, [], None

    def review_claims(self, trace, context, claims, alternatives):
        return dict(purposes=self.first["purposes"], supported_claims=list(range(len(claims))),
                    comparisons=["compatible"] * len(alternatives))


def output(purposes, kind, ref, quote):
    return dict(status="answer", topic_ref=ref, answer="模型误写：立刻执行。", citations=[ref],
                purposes=purposes, claims=[dict(kind=kind, ref=ref, quote=quote)])


class EvidencePurposeTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        root = Path(temp)
        (root / "config").mkdir()
        documents = []
        for doc, family, kind, body in [(key, "handover", "sop", body) for key, body in RULES.items()] + [
            ("A3", "progress", "minutes", MINUTES),
            ("B1", "print", "sop", "南库的歧管使用原编号打印标记。"),
        ]:
            path = doc + ".md"
            (root / path).write_text(f"## {doc}#{family} 歧管\n{body}", "utf-8")
            documents.append(dict(id=doc, title="歧管", path=path, space="south" if doc == "B1" else "north", source_type=kind,
                                  recorded_on="2026-11-20", visibility="space_member", release="R0"))
        (root / "config/manifest.json").write_text(json.dumps(dict(
            documents=documents, releases={"R0": {"documents": [doc["id"] for doc in documents]}},
            spaces={"north": {"name": "北库", "owner": "苏主管"}, "south": {"name": "南库", "owner": "季主管"}},
            actors={"reader": {"member": ["north", "south"], "owner": []},
                    "owner": {"member": ["north", "south"], "owner": ["north"]}},
        )), "utf-8")
        self.h = Harness(self.db, root)
        execute(self.db, self.h, "ingest")

    def ask(self, model, question, mode="scoped_bm25", **params):
        self.h.model = model
        return execute(self.db, self.h, "ask", actor="reader", workspace="north", question=question,
                       as_of=AT, mode=mode, **params)

    def test_progress_and_partial_mixed_answer(self):
        reply = self.ask(Model(output(["fact", "requirement"], "fact", "A3#progress", "歧管已完成压力复测。")),
                         "歧管进展如何，现行交接要求是什么？")["result"]
        self.assertEqual(reply["status"], "answer")
        for value in ("压力复测", "2026-11-20", "缺少足够依据"):
            self.assertIn(value, reply["answer"])
        self.assertNotIn("立刻执行", reply["answer"])
        self.assertEqual(reply["decisive_citations"], [])

    def test_proposal_cannot_become_requirement_or_drop_qualification(self):
        for kind, quote in [("requirement", MINUTES), ("proposal", "周四开始交接")]:
            reply = self.ask(Model(output([kind], kind, "A3#progress", quote)), "歧管交接安排？")["result"]
            self.assertEqual(reply["status"], "need_evidence")
        proposal = self.ask(Model(output(["proposal"], "proposal", "A3#progress", MINUTES)),
                            "歧管会上有什么提议？")["result"]
        self.assertIn("尚待确认", proposal["answer"])

    def test_single_citation_cannot_hide_active_conflict_outside_retrieval(self):
        a, b = "A1#handover", "A2#handover"
        claim = output(["requirement"], "requirement", a, RULES["A1"])
        model = Model(claim, claim)

        def one_sided(*args):
            return [row for row in _retrieve(*args) if row["ref"] != b]

        with patch("agent_harness.hybrid._retrieve", side_effect=one_sided):
            for mode in ("scoped_bm25", "auto", "tool_agent"):
                with self.subTest(mode=mode):
                    calls = [dict(id="read-a", function=dict(name="read_clause_context", arguments=json.dumps({"ref": a})))]
                    turns = iter([(None, calls, None), (claim, [], None)])
                    model.next_turn = lambda *_args: next(turns)
                    self.h.embedder = SimpleNamespace(name="fixture", scores=lambda _query, bodies: [1] * len(bodies))
                    run = self.ask(model, "歧管交接佩戴徽章要求？", mode=mode)
                    self.assertEqual(run["result"]["status"], "conflict")
                    self.assertEqual(run["result"]["citations"], [a, b])
                    self.assertIsNotNone(run["result"]["ticket"])
                    self.assertNotIn("必须佩戴", run["result"]["answer"])
                    self.assertEqual(run["continuation"]["conflict_refs"], [a, b])

    def test_structured_path_retains_deterministic_signed_amount_conflicts(self):
        a, b = "A1#handover", "A2#handover"
        for ref, amount in [(a, 100), (b, 200)]:
            self.db.execute("UPDATE chunks SET body=?, amount=? WHERE ref=?",
                            (f"歧管交接费用上限为 {amount} 元/次。", amount, ref))
        self.db.commit()
        claim = output(["requirement"], "requirement", a, "歧管交接费用上限为 100 元/次。")
        result = self.ask(Model(claim), "歧管交接每次费用上限？")["result"]
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["citations"], [a, b])

    def test_independent_review_rejects_wrong_purpose_and_wrong_topic(self):
        for question, purpose, reason in [
            ("歧管交接必须佩戴哪种徽章？", "requirement", "purpose_mismatch"),
            ("歧管交接时实际清点了多少枚徽章？", "fact", "irrelevant_or_unsupported_claim"),
        ]:
            with self.subTest(question=question):
                wrong = output(["fact"], "fact", "A3#progress", "歧管已完成压力复测。")
                client = Mock()

                def complete(*, messages, **config):
                    if messages[0]["content"] == REVIEW_PROMPT:
                        payload = json.loads(messages[1]["content"])
                        self.assertEqual(payload["question"], question)
                        self.assertNotIn("purposes", payload)
                        self.assertNotIn("answer", payload)
                        response = dict(purposes=[purpose], supported_claims=[], comparisons=[])
                    else:
                        response = wrong
                    return SimpleNamespace(choices=[SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps(response)), finish_reason="stop",
                    )], id="fixture", model="fixture", usage=None)

                client.chat.completions.create.side_effect = complete
                run = self.ask(GroundedChatModel(client, RuntimeError, "fixture"), question)
                self.assertEqual(run["result"]["status"], "need_evidence")
                self.assertNotIn("压力复测", run["result"]["answer"])
                self.assertTrue(any(e.get("reason") == reason for e in run["events"]))
                self.assertTrue(any(e.get("task") == "claim_review" for e in run["events"]))

    def test_terminal_review_failure_stops_fast_and_tool_routes(self):
        class ProviderError(Exception):
            def __init__(self, status):
                self.status_code = status

        question = "歧管压力复测的进展如何？"
        claim = output(["fact"], "fact", "A3#progress", "歧管已完成压力复测。")
        self.h.embedder = SimpleNamespace(name="fixture", scores=lambda q, bodies: [0.] * len(bodies))
        for mode, handoff in (("scoped_bm25", False), ("auto", False), ("auto", True)):
            for status, attempts in ((401, 1), (503, 3)):
                with self.subTest(mode=mode, handoff=handoff, status=status):
                    calls = []

                    def complete(*, messages, **config):
                        if messages[0]["content"] == REVIEW_PROMPT:
                            calls.append("review")
                            raise ProviderError(status)
                        reply = claim
                        if handoff and not calls:
                            reply = dict(status="need_evidence", answer="待核实", citations=[])
                        calls.append("answer")
                        message = SimpleNamespace(content=json.dumps(reply), tool_calls=[])
                        return SimpleNamespace(id="test", model="test", usage=None,
                                               choices=[SimpleNamespace(message=message, finish_reason="stop")])

                    client = Mock()
                    client.chat.completions.create.side_effect = complete
                    model = ToolCallingChatModel(client, ProviderError, "test")
                    with patch("agent_harness.model_client.sleep"):
                        run = self.ask(model, question, mode=mode)
                    self.assertEqual(calls, ["answer"] * (1 + handoff) + ["review"] * attempts)
                    self.assertEqual(run["result"]["status"], "need_evidence")
                    self.assertEqual(run["result"]["model_status"], "provider_error")
                    self.assertEqual(run["result"]["citations"], [])
                    self.assertNotIn("压力复测", run["result"]["answer"])
                    if handoff:
                        self.assertTrue(any(e["step"] == "agent_stop" and e["reason"] == "provider_error"
                                            for e in run["events"]))

    def test_independent_review_checks_other_active_rules_and_fails_closed(self):
        a, b = "A1#handover", "A2#handover"
        alternative = "领用记录完成后方可转交歧管。"
        self.db.execute("UPDATE chunks SET body=? WHERE ref=?", (alternative, b))
        self.db.commit()
        model = Model(output(["requirement"], "requirement", a, RULES["A1"]))

        for comparisons, status in [([], "need_evidence"), (["compatible"], "answer"),
                                    (["conflict"], "conflict")]:
            with self.subTest(comparisons=comparisons):
                with patch.object(model, "review_claims", return_value=dict(
                    purposes=["requirement"], supported_claims=[0], comparisons=comparisons,
                )) as review:
                    result = self.ask(model, "歧管交接佩戴徽章要求？")["result"]
                self.assertEqual(result["status"], status)
                self.assertEqual(review.call_args.args[-1],
                                 [dict(claim=0, ref=b, body=alternative, conditions={})])
                if status == "conflict":
                    self.assertEqual(result["citations"], [a, b])

    def test_review_does_not_receive_an_unauthorized_competing_rule(self):
        a = "A1#handover"
        self.db.execute("UPDATE docs SET visibility='allowlist' WHERE id='A2'")
        self.db.commit()
        model = Model(output(["requirement"], "requirement", a, RULES["A1"]))
        with patch.object(model, "review_claims", wraps=model.review_claims) as review:
            result = self.ask(model, "歧管交接佩戴徽章要求？")["result"]
        self.assertEqual(result["status"], "answer")
        self.assertEqual(result["citations"], [a])
        self.assertEqual(review.call_args.args[-1], [])

    def test_conflict_survives_later_model_choice_and_is_deduplicated(self):
        a, b = "A1#handover", "A2#handover"
        conflict = dict(status="conflict", topic_ref=b, answer="证据相反", citations=[a, b], conflict_refs=[b, a])
        first = self.ask(Model(conflict), "歧管交接佩戴徽章要求？")
        second = self.ask(Model(output(["requirement"], "requirement", a, RULES["A1"])),
                          "请给出结论。", continue_from=first["run_id"])
        for run in (first, second):
            self.assertEqual(run["result"]["status"], "conflict")
            self.assertEqual(run["result"]["citations"], [a, b])
            self.assertNotIn("必须佩戴", run["result"]["answer"])
        self.assertEqual(first["result"]["ticket"], second["result"]["ticket"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM ticket_evidence").fetchone()[0], 2)

    def test_auto_keeps_conflict_after_tools_open_both_sources(self):
        a, b = "A1#handover", "A2#handover"
        conflict = dict(status="conflict", topic_ref=b, answer="证据相反", citations=[b, a], conflict_refs=[b, a])
        calls = [dict(id=ref, function=dict(name="read_clause_context", arguments=json.dumps({"ref": ref})))
                 for ref in (b, a)]
        claimed = output(["requirement"], "requirement", b, RULES["A2"])
        model = Model(conflict)
        turns = iter([(None, calls, None), (claimed, [], None)])
        model.next_turn = lambda *_args: next(turns)
        self.h.embedder = SimpleNamespace(name="fixture", scores=lambda _query, bodies: [1] * len(bodies))
        result = self.ask(model, "歧管交接佩戴徽章要求？", mode="auto")
        self.assertEqual(result["result"]["status"], "conflict")
        self.assertEqual(result["result"]["citations"], [a, b])
        self.assertEqual([e["returned_refs"] for e in result["events"] if e["step"] == "tool_step"], [[b], [a]])

    def test_verified_conditions_can_resolve_conflict_for_selected_object(self):
        a, b = "A1#handover", "A2#handover"
        for ref, scope, body in [(a, "持有证书", "持有证书的人可以交接歧管。"),
                                 (b, "无证人员", "无证人员禁止交接歧管。")]:
            self.db.execute("UPDATE chunks SET body=? WHERE ref=?", (body, ref))
            self.db.execute("INSERT INTO clause_conditions VALUES(?,?)", (ref, json.dumps({"资质": scope})))
        self.db.commit()
        first = self.ask(Model(dict(status="conflict", topic_ref=a, answer="分歧", citations=[a, b],
                                    conflict_refs=[a, b])), "怎么交接歧管？")
        self.assertEqual(first["result"]["status"], "conflict")
        second = self.ask(Model(output(["requirement"], "requirement", a, "持有证书的人可以交接歧管。")),
                          "我是持有证书的人，怎么交接歧管？", continue_from=first["run_id"])
        self.assertEqual(second["result"]["status"], "answer")
        self.assertEqual(second["result"]["citations"], [a])
        for ref, group, body in [(a, "持有证书", "持有证书的人可以交接歧管。"),
                                 (b, "无证人员", "无证人员禁止交接歧管。")]:
            model = Model(output(["requirement"], "requirement", ref, body))
            with patch.object(model, "review_claims", wraps=model.review_claims) as review:
                independent = self.ask(model, f"我是{group}，怎么交接歧管？")
            self.assertEqual(independent["result"]["status"], "answer")
            self.assertEqual(independent["result"]["citations"], [ref])
            self.assertEqual(review.call_args.args[-1], [])

    def test_parallel_replacement_and_withdrawal_preserve_old_releases(self):
        from agent_harness.hybrid import _pool
        from agent_harness.harness import instant

        before = "2026-11-30T09:59:59+08:00"
        first, second = "A1#handover", "A2#handover"

        def publish(operation, target=None, body="交接歧管需要登记。"):
            candidate = self.db.execute(
                """INSERT INTO raw_candidates(space,source,digest,start_offset,end_offset,quote,extraction,imported_by)
                   VALUES('north','新记录',?,0,?,?,'{}','owner') RETURNING id""",
                (operation, len(body), body),
            ).fetchone()[0]
            self.db.commit()
            approval = execute(self.db, self.h, "review_approve", actor="owner", candidate=candidate,
                               operation=operation, replaces=target, family="handover", rule_text=body,
                               effective_from=AT)["result"]
            params = dict(actor="owner", candidate=candidate, revision=approval["revision"])
            result = execute(self.db, self.h, "review_publish", **params)["result"]
            self.assertEqual(execute(self.db, self.h, "review_publish", **params)["result"], result)
            return result

        def active(release=None, at=AT, project="north"):
            rows, _, _ = _pool(self.h, "reader", self.h._release(release), project, instant(at))
            return {row["ref"] for row in rows if row["source_type"] == "sop"}

        prior_conflict = self.ask(Model(dict(status="conflict", topic_ref=first, answer="分歧",
                                             citations=[first, second], conflict_refs=[first, second])),
                                  "歧管交接要求？")

        parallel = publish("parallel")
        self.assertEqual(active(), {first, second, parallel["ref"]})
        replacement = publish("replace", first)
        self.assertEqual(active(), {second, parallel["ref"], replacement["ref"]})
        resolved = self.ask(Model(output(["requirement"], "requirement", replacement["ref"], "交接歧管需要登记。")),
                            "再查歧管交接。", continue_from=prior_conflict["run_id"])
        self.assertEqual(resolved["result"]["status"], "answer")
        self.assertTrue(any(e["step"] == "conflict_resolution" and e["reason"] == "effective_replacement"
                            for e in resolved["events"]))
        self.assertEqual(active(at=before), {first, second})
        withdrawal = publish("withdraw", replacement["ref"])
        self.assertEqual(withdrawal["withdrawn_ref"], replacement["ref"])
        self.assertEqual(active(), {second, parallel["ref"]})
        self.assertEqual(active("R0"), {first, second})
        self.assertEqual(active(replacement["release"]), {second, parallel["ref"], replacement["ref"]})
        self.assertEqual(active(project="south"), active("R0", project="south"))
        self.assertEqual(active(project="south"), {"B1#print"})

    def test_adding_reference_media_keeps_original_manifest_and_snapshot(self):
        original = dict(self.h._release("R0"))
        pack = self.h.pack
        (pack / "A8.md").write_text("## A8#progress 歧管\n项目审查已完成。", "utf-8")
        (pack / "config/source_media.json").write_text(json.dumps([dict(
            id="A8", path="A8.md", title="项目审查", space="north", source_type="minutes",
            recorded_on="2026-11-29", visibility="space_member", release="R0",
        )]), "utf-8")
        self.db.execute("INSERT INTO readers VALUES('A1','pending_reader')")
        with patch.object(Harness, "_load_documents", side_effect=ValueError("media load failed")):
            with self.assertRaisesRegex(ValueError, "media load failed"):
                Harness(self.db, pack)
        self.assertTrue(self.db.in_transaction)
        self.assertIsNotNone(self.db.execute("SELECT 1 FROM readers WHERE actor='pending_reader'").fetchone())
        self.assertEqual(dict(self.h._release()), original)
        fresh = Harness(self.db, pack)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(dict(fresh._release("R0")), original)
        self.assertNotEqual(fresh._release()["name"], "R0")
        ref_seq = self.db.execute("SELECT release_seq FROM docs WHERE id='A8'").fetchone()[0]
        self.assertGreater(ref_seq, original["seq"])
        self.db.rollback()
        self.assertIsNone(self.db.execute("SELECT 1 FROM readers WHERE actor='pending_reader'").fetchone())
        self.assertEqual(dict(fresh._release()), original)
        self.assertNotEqual(Harness(self.db, pack)._release()["name"], "R0")
        self.assertFalse(self.db.in_transaction)

    def test_retired_middle_replacement_keeps_predecessor_suppressed(self):
        from agent_harness.hybrid import _pool
        from agent_harness.harness import instant

        seq = self.h._release()["seq"]
        for doc_id, ref, body, starts, replaces in [
            ("U10", "U10#handover", "领用记录完成后方可转交歧管。", "2026-12-01T10:00:00+08:00", "A1#handover"),
            ("U11", "U11#handover", "双人核对后方可转交歧管。", "2026-12-02T10:00:00+08:00", "U10#handover"),
        ]:
            self.db.execute(
                "INSERT INTO docs VALUES(?,?,'north','sop','space_member',?,?)",
                (doc_id, seq, starts[:10], doc_id),
            )
            self.db.execute(
                "INSERT INTO chunks(ref,doc,family,body,starts,replaces) VALUES(?,?,?,?,?,?)",
                (ref, doc_id, "handover", body, starts, replaces),
            )
            self.db.execute("INSERT INTO rule_windows VALUES(?,?,?,?)", (ref, starts, None, replaces))
        self.db.execute(
            "INSERT INTO knowledge_retirements VALUES(?,?,?,?,?)",
            ("U10#handover", seq, "2026-12-02T10:00:00+08:00", "replace", "U11#handover"),
        )
        self.db.commit()

        at = instant("2026-12-03T10:00:00+08:00")
        rows, _, _ = _pool(self.h, "reader", self.h._release(), "north", at)
        refs = {r["ref"] for r in rows if r["space"] == "north" and r["source_type"] == "sop"}
        self.assertEqual(refs, {"A2#handover", "U11#handover"})

        scoped_rows, _, _ = _pool(
            self.h, "reader", self.h._release(), "north", at, group_refs=["A1#handover", "U11#handover"]
        )
        self.assertEqual({r["ref"] for r in scoped_rows}, {"U11#handover"})

    def test_competing_requirements_deduplicates_symmetric_pairs(self):
        from agent_harness.evidence import competing_requirements
        from agent_harness.hybrid import _pool
        from agent_harness.harness import instant

        a, b = "A1#handover", "A2#handover"
        self.db.execute("UPDATE chunks SET body='领用记录完成后方可转交歧管。' WHERE ref=?", (b,))
        self.db.commit()
        rows, _, _ = _pool(self.h, "reader", self.h._release(), "north", instant(AT))
        by_ref = {r["ref"]: r for r in rows if r["ref"] in (a, b)}
        claims = [
            {"kind": "requirement", "ref": a, "quote": by_ref[a]["body"]},
            {"kind": "requirement", "ref": b, "quote": by_ref[b]["body"]},
        ]
        conflicts, alternatives = competing_requirements(claims, by_ref, by_ref, "歧管交接要求？")
        self.assertEqual(conflicts, set())
        self.assertEqual(len(alternatives), 1)

    def test_independent_review_trims_irrelevant_extra_claim_when_primary_supported(self):
        from agent_harness.harness import tokens

        self.db.execute("UPDATE docs SET visibility='allowlist' WHERE id='A2'")
        self.db.execute(
            "INSERT INTO docs VALUES('A4',1,'north','sop','space_member','2026-11-20','A4')"
        )
        extra_body = "歧管雨天转交时物料上限降为 150 元。"
        chunk_id = self.db.execute(
            "INSERT INTO chunks(ref,doc,family,body,starts) VALUES('A4#rain','A4','rain',?,'2026-11-20T00:00:00+08:00') RETURNING id",
            (extra_body,),
        ).fetchone()[0]
        self.db.execute(
            "INSERT INTO rule_windows VALUES('A4#rain','2026-11-20T00:00:00+08:00',NULL,NULL)"
        )
        self.db.execute("INSERT INTO search(rowid,tokens) VALUES(?,?)", (chunk_id, " ".join(tokens(extra_body))))
        self.db.commit()

        a, extra = "A1#handover", "A4#rain"
        answer_out = {
            "status": "answer", "topic_ref": a, "answer": "附带了无关雨天规则。",
            "purposes": ["requirement"],
            "claims": [
                {"kind": "requirement", "ref": a, "quote": RULES["A1"]},
                {"kind": "requirement", "ref": extra, "quote": "歧管雨天转交时物料上限降为 150 元。"},
            ],
            "citations": [a, extra], "conflict_refs": [], "amount": None, "unit": None,
        }
        model = Model(answer_out)
        with patch.object(model, "review_claims", return_value={
            "purposes": ["requirement"], "supported_claims": [0], "comparisons": [],
        }):
            run = self.ask(model, "歧管交接佩戴徽章要求？")
        self.assertEqual(run["result"]["status"], "answer")
        self.assertEqual(run["result"]["citations"], [a])
        self.assertNotIn("150", run["result"]["answer"])

        mixed = {
            "status": "answer", "topic_ref": a, "answer": "混合。",
            "purposes": ["requirement", "fact"],
            "claims": [
                {"kind": "requirement", "ref": a, "quote": RULES["A1"]},
                {"kind": "fact", "ref": "A3#progress", "quote": "歧管已完成压力复测。"},
            ],
            "citations": [a, "A3#progress"], "conflict_refs": [], "amount": None, "unit": None,
        }
        mixed_model = Model(mixed)
        with patch.object(mixed_model, "review_claims", return_value={
            "purposes": ["requirement", "fact"], "supported_claims": [0], "comparisons": [],
        }):
            rejected = self.ask(mixed_model, "歧管交接佩戴徽章要求？以及进度如何？")
        self.assertEqual(rejected["result"]["status"], "need_evidence")
