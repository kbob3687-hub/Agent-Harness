import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_harness.harness import Harness, execute
from agent_harness.raw_ingest import stage_sources


AT = "2027-01-01T00:00:00+08:00"


class GeneralRuleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "config").mkdir()
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        docs = []

        def doc(key, text, space="a", kind="policy", **meta):
            filename = f"{key}.md"
            (self.root / filename).write_text(text, "utf-8")
            docs.append(dict(id=key, path=filename, title="活动执行说明", space=space,
                             source_type=kind, release="R0", recorded_on="2026-12-01",
                             **({"visibility": "space_member"} | meta)))

        doc("旧版", "人群定向：首次下单的用户。")
        doc("投放-v2", "## 人群定向\n持有会员卡即可参加。自2027年1月1日起生效。", replaces="旧版")
        doc("settlement-A", "## 结算口径\n以签收的订单为准。")
        doc("settlement-B", "结算口径：按完成核销的订单结算。", space="b")
        doc("复盘", "人群定向：所有注册用户。", kind="minutes")
        doc("secret", "人群定向：内部测试账户。", visibility="allowlist", allowed_users=["owner"])
        manifest = dict(documents=docs, releases={"R0": {"documents": [d["id"] for d in docs]}},
                        spaces={"a": {"name": "甲项目", "owner": "甲负责人"},
                                "b": {"name": "乙项目", "owner": "乙负责人"}},
                        actors={"reader": {"member": ["a", "b"]}, "single": {"member": ["a"]},
                                "owner": {"member": ["a"], "owner": ["a"]}})
        (self.root / "config/manifest.json").write_text(json.dumps(manifest), "utf-8")
        self.h = Harness(self.db, self.root)
        self.run_cmd("ingest")

    def run_cmd(self, command, **args):
        return execute(self.db, self.h, command, **args)["result"]

    def ask(self, question, **args):
        return self.run_cmd("ask", **(dict(question=question, workspace="a", actor="reader", as_of=AT) | args))

    def test_plain_text_markdown_time_boundary_and_authorized_lineage(self):
        old = self.ask("这个活动的人群定向规则改了吗？", as_of="2026-12-31T23:59:59+08:00")
        self.assertEqual(old["status"], "answer")
        self.assertIn("首次下单", old["answer"])
        current = self.ask("这个活动的人群定向规则改了吗？")
        self.assertIn("持有会员卡", current["answer"])
        self.assertIn("替代 " + old["citations"][0], current["answer"])
        self.assertNotIn("内部测试", current["answer"])
        self.assertNotIn("所有注册", current["answer"])
        again = self.run_cmd("ingest")
        self.assertEqual(again["chunks"], 6)
        limited = self.ask("人群定向规则改了吗？", group_refs=current["citations"])
        self.assertNotIn(old["citations"][0], limited["answer"])

    def test_compare_requires_both_projects_and_evidence(self):
        question = "甲项目和乙项目的结算口径有什么区别？"
        comparison = self.ask(question)
        self.assertEqual(comparison["status"], "answer")
        self.assertEqual(len(comparison["citations"]), 2)
        self.assertIn("【甲项目】以签收的订单为准", comparison["answer"])
        self.assertIn("【乙项目】结算口径：按完成核销的订单结算", comparison["answer"])
        self.assertEqual(self.ask(question, actor="single")["status"], "deny")
        self.assertEqual(self.ask(question, group_refs=comparison["citations"][:1])["status"], "need_evidence")
        self.assertEqual(self.ask("外部审计员如何排班？")["status"], "need_evidence")

    def test_invalid_replacement_rolls_back_import(self):
        path = self.root / "config/manifest.json"
        manifest = json.loads(path.read_text("utf-8"))
        manifest["documents"][0]["replaces"] = "投放-v2"
        path.write_text(json.dumps(manifest), "utf-8")
        with closing(sqlite3.connect(":memory:")) as db:
            h = Harness(db, self.root)
            with self.assertRaisesRegex(ValueError, "替代链"):
                execute(db, h, "ingest")
            self.assertEqual(db.execute("SELECT count(*) FROM chunks").fetchone()[0], 0)

    def test_assignment_list_under_an_ordinary_title(self):
        from agent_harness.rule_text import document_sections

        text = "# 执行说明\n发货方式：门店自提。\n对账周期：每个自然月。"
        clauses = list(document_sections(text, {"id": "门店指南", "title": "执行说明"}))
        self.assertEqual([c[1] for c in clauses], ["发货方式", "对账周期"])
        self.assertNotEqual(clauses[0][0], clauses[1][0])

    def test_raw_extraction_review_conflict_and_snapshot_replay(self):
        source = self.root / "周会纪要.txt"
        quote = "负责人已批准甲项目的结算口径，今后以发货的订单为准。"
        source.write_text(quote, "utf-8")

        class Extractor:
            def extract(self, text, projects):
                return {"kind": "meeting", "claims": [dict(quote=text, project="a", subject="结算口径",
                                                          value="以发货的订单为准")]}, {}

        staging = self.root / "staging"
        report, = stage_sources([source], staging, {"a": "甲项目"}, Extractor())
        artifact = staging / report["artifact"]
        candidate, = self.run_cmd("review_import", workspace="a", actor="reader", source=source,
                                  artifact=artifact)["candidates"]
        extracted = self.run_cmd("review_list", workspace="a", actor="owner")["candidates"][0]["extraction"]
        approval = dict(candidate=candidate, family=extracted["suggested_family"],
                        rule_value=extracted["suggested_value"], effective_from=AT)
        self.assertEqual(self.run_cmd("review_approve", actor="reader", **approval)["status"], "deny")
        with self.assertRaisesRegex(ValueError, "逐字"):
            self.run_cmd("review_approve", actor="owner", **(approval | {"rule_value": "虚构取值"}))
        old = self.ask("结算口径是什么？")
        approved = self.run_cmd("review_approve", actor="owner", **approval)
        published = self.run_cmd("review_publish", actor="owner", candidate=candidate, revision=approved["revision"])
        self.assertEqual(self.ask("结算口径是什么？", release="R0")["citations"], old["citations"])
        self.assertEqual(self.ask("结算口径是什么？", group_refs=[published["ref"]])["status"], "answer")
        conflict = self.ask("结算口径是什么？")
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(set(conflict["citations"]), {*old["citations"], published["ref"]})
        self.assertEqual(self.ask("结算口径是什么？")["ticket"], conflict["ticket"])

        class OneSidedModel:
            def generate(self, trace, context, evidence, correction=None):
                row, = evidence
                return dict(status="answer", topic_ref=row["ref"], answer="模型只选了一条。",
                            citations=[row["ref"]], quotes=[dict(ref=row["ref"], quote=row["body"])]), None

        self.h.model = OneSidedModel()
        self.assertEqual(self.ask("结算口径是什么？", mode="scoped_bm25", top_k=1)["status"], "conflict")
