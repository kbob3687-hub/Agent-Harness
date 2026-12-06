import json
import sqlite3
import unittest
from unittest.mock import Mock, patch

from threading import Event

from agent_harness.feishu import FeishuError
from agent_harness.feishu_bot import enqueue_message, group_answer, process_message
from agent_harness.feishu_webhook import _card_response
from agent_harness.harness import Harness, execute


PROPOSAL = "青禾夜间交接的异常件目前只有一人核对，建议改成两人确认。"
DECISION = (
    "确认：仅青禾夜班交接异常件时须由两人确认，普通件和白班照旧，"
    "2026年12月1日20:00起执行。"
)
ENV = {
    "FEISHU_GROUP_ID": "oc_demo", "FEISHU_BOT_OPEN_ID": "ou_bot",
    "FEISHU_GROUP_ACTOR": "dual", "FEISHU_GROUP_CAPTURE_PROJECT": "qinghe",
    "FEISHU_ACTOR_OPEN_IDS": '{"q_owner":"ou_owner"}',
    "FEISHU_WORKBENCH_URL": "https://workbench.example.test",
}


def event():
    return {"event": {
        "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_zhou"}},
        "message": {"message_id": "om_capture", "chat_id": "oc_demo", "chat_type": "group",
                    "message_type": "text", "thread_id": "omt_discussion",
                    "content": json.dumps({"text": "@_bot 沉淀上述结论"}),
                    "mentions": [{"key": "@_bot", "id": {"open_id": "ou_bot"}}]},
    }}


def messages():
    def item(mid, ms, text, chat="oc_demo"):
        return dict(message_id=mid, create_time=str(ms), msg_type="text", chat_id=chat,
                    sender={"sender_type": "user"}, body={"content": json.dumps({"text": text})})
    return [item("om_later", 6, "不应读取命令后的发言"),
            item("om_capture", 5, "沉淀上述结论"),
            item("om_other", 4, "另一个群的资料", "oc_other"),
            item("om_owner", 3, DECISION), item("om_staff", 2, PROPOSAL)]


class DiscussionCaptureTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.h = Harness(self.db)
        execute(self.db, self.h, "ingest")
        self.enterContext(patch.dict("os.environ", {**ENV, "FEISHU_GROUP_API_KEY": "fixture"}))
        self.client = Mock()
        self.client.discussion_messages.return_value = messages()
        self.model = Mock()
        self.model.extract.return_value = ({"claims": [{
            "quote": DECISION, "project": "qinghe", "effective_text": "2026年12月1日20:00",
            "rule_text": "青禾夜班交接异常件时，须由两人确认。普通件和白班照旧。",
        }]}, {})
        self.enterContext(patch("agent_harness.feishu_capture.DiscussionModel.connect", return_value=self.model))

    def test_mentions_stage_verified_draft_and_send_owner_card_once(self):
        self.assertTrue(enqueue_message(self.db, event()))
        self.client.reply_card.side_effect = [RuntimeError("temporary reply failure"), "om_reply"]
        with patch("agent_harness.feishu_bot._ask_backend") as ask:
            self.assertTrue(process_message(self.db, self.client))
            with self.db:
                self.db.execute("UPDATE feishu_bot_messages SET ready_at=0")
            self.assertTrue(process_message(self.db, self.client))
        ask.assert_not_called()
        self.assertFalse(enqueue_message(self.db, event()))
        self.model.extract.assert_called_once_with(PROPOSAL + "\n" + DECISION, {"qinghe": "青禾"})
        self.assertEqual(self.client.discussion_messages.call_args.args[:2], ("oc_demo", "omt_discussion"))
        self.client.send_review_card.assert_called_once()
        owner, card, _ = self.client.send_review_card.call_args.args
        self.assertEqual(owner, "ou_owner")
        self.assertIn("12-01T20:00", json.dumps(card, ensure_ascii=False))
        row, = self.db.execute("SELECT * FROM raw_candidates").fetchall()
        draft = json.loads(row["extraction"])
        self.assertEqual((row["state"], row["quote"]), ("pending", DECISION))
        self.assertEqual(draft["source_message_ids"], ["om_owner"])
        self.assertIn(f"candidate={row['id']}", json.dumps(card))
        self.assertIsNone(row["published_ref"])

    def test_disabled_project_and_unverifiable_quote_do_not_notify(self):
        with patch.dict("os.environ", {"FEISHU_GROUP_CAPTURE_PROJECT": ""}):
            self.assertTrue(enqueue_message(self.db, event()))
            self.assertTrue(process_message(self.db, self.client))
            self.client.discussion_messages.assert_not_called()
        with self.db:
            self.db.execute("UPDATE feishu_bot_messages SET status='verified'")
        self.model.extract.return_value[0]["claims"][0]["quote"] = DECISION + "模型补造内容"
        self.assertTrue(process_message(self.db, self.client))
        self.client.send_review_card.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM raw_candidates").fetchone()[0], 0)

    def test_natural_capture_phrases_and_question_guard(self):
        from agent_harness.feishu_bot import is_capture_command

        for phrase in (
            "沉淀上述结论",
            "把刚才讨论的结论沉淀一下",
            "帮我记录刚才定下来的规则",
            "总结一下上面的口径",
            "收录刚才讨论的规则！",
        ):
            with self.subTest(capture=phrase):
                self.assertTrue(is_capture_command(phrase))

        for question in (
            "上次例会总结了什么规则？",
            "怎么沉淀结论？",
            "上次例会总结的规则生效了吗",
            "请按照刚才总结的规则执行报销",
            "青禾记录的规则有哪些",
        ):
            with self.subTest(normal_qa=question):
                self.assertFalse(is_capture_command(question))

        natural_event = event()
        natural_event["event"]["message"]["message_id"] = "om_natural_capture"
        natural_event["event"]["message"]["content"] = json.dumps({"text": "@_bot 把刚才讨论的结论沉淀一下"})
        self.client.discussion_messages.return_value = [
            *messages(),
            dict(message_id="om_natural_capture", create_time="5", msg_type="text", chat_id="oc_demo",
                 sender={"sender_type": "user"}, body={"content": json.dumps({"text": "把刚才讨论的结论沉淀一下"})}),
        ]
        self.assertTrue(enqueue_message(self.db, natural_event))
        with patch("agent_harness.feishu_bot._ask_backend") as ask:
            self.assertTrue(process_message(self.db, self.client))
        ask.assert_not_called()
        self.client.send_review_card.assert_called_once()

    def test_capture_permission_denied_replies_without_infinite_retry(self):
        perm_event = event()
        perm_event["event"]["message"]["message_id"] = "om_perm_denied"
        self.client.discussion_messages.side_effect = FeishuError("飞书 API HTTP 400，错误码 99991672", code=99991672)
        self.assertTrue(enqueue_message(self.db, perm_event))
        self.assertTrue(process_message(self.db, self.client))
        self.client.reply_card.assert_called_once()
        card = self.client.reply_card.call_args.args[1]
        self.assertIn("99991672", json.dumps(card, ensure_ascii=False))
        status = self.db.execute(
            "SELECT status, attempts FROM feishu_bot_messages WHERE message_id='om_perm_denied'"
        ).fetchone()
        self.assertEqual((status["status"], status["attempts"]), ("sent", 0))

    def test_owner_can_approve_discussion_card_and_group_answer_updates(self):
        kit_decision = "青禾项目确认一下，今后活动物料报销统一按 380 元/场执行"
        kit_rule = "青禾普通场次的现场物料采购，每场上限 380 元。"
        kit_event = event()
        kit_event["event"]["message"]["message_id"] = "om_kit_capture"
        self.client.discussion_messages.return_value = [
            dict(message_id="om_kit_msg", create_time="3", msg_type="text", chat_id="oc_demo",
                 sender={"sender_type": "user"}, body={"content": json.dumps({"text": kit_decision})}),
            dict(message_id="om_kit_capture", create_time="5", msg_type="text", chat_id="oc_demo",
                 sender={"sender_type": "user"}, body={"content": json.dumps({"text": "沉淀上述结论"})}),
        ]
        self.model.extract.return_value = ({"claims": [{
            "quote": kit_decision, "project": "qinghe", "effective_text": None, "rule_text": kit_rule,
        }]}, {})
        self.assertTrue(enqueue_message(self.db, kit_event))
        self.assertTrue(process_message(self.db, self.client))
        _, card, _ = self.client.send_review_card.call_args.args
        card_json = json.dumps(card, ensure_ascii=False)
        self.assertIn("Q01#kit", card_json)
        actions = [
            button["value"]
            for block in card["elements"]
            if block["tag"] == "action"
            for button in block["actions"]
            if "value" in button
        ]
        approve_value = next(v for v in actions if v["action"] == "approve_feishu_discussion")

        notify = Event()
        denied = _card_response(self.db, notify, "ou_zhou", approve_value, None, None)
        self.assertEqual(denied["toast"]["type"], "error")
        self.assertEqual(
            self.db.execute("SELECT state FROM raw_candidates WHERE id=?", (approve_value["candidate"],)).fetchone()[0],
            "pending",
        )

        approved = _card_response(self.db, notify, "ou_owner", approve_value, None, None)
        self.assertEqual(approved["toast"]["type"], "success")
        self.assertEqual(approved["card"]["data"]["header"]["template"], "green")
        row = self.db.execute(
            "SELECT state, published_ref FROM raw_candidates WHERE id=?", (approve_value["candidate"],)
        ).fetchone()
        self.assertEqual(row["state"], "published")
        self.assertTrue(row["published_ref"].endswith("#kit"))

        duplicate = _card_response(self.db, notify, "ou_owner", approve_value, None, None)
        self.assertEqual(duplicate["toast"]["type"], "info")

        class FakeModel:
            def generate(self, trace, context, evidence, correction=None):
                item = next(e for e in evidence if e["ref"] == row["published_ref"])
                return {
                    "status": "answer", "topic_ref": item["ref"],
                    "answer": "青禾普通场次现场物料采购每场上限 380 元。",
                    "purposes": ["requirement"],
                    "claims": [{"kind": "requirement", "ref": item["ref"], "quote": item["body"]}],
                    "citations": [item["ref"]], "conflict_refs": [], "amount": 380, "unit": "场",
                }, None

            def review_claims(self, trace, context, claims, alternatives):
                return {"purposes": ["requirement"], "supported_claims": [0],
                        "comparisons": ["compatible"] * len(alternatives)}

        self.h.model = FakeModel()
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01"}):
            qa = group_answer(self.h, "青禾普通场次的现场物料每场上限多少？")
        self.assertEqual(qa["amount"], 380)
        self.assertEqual(qa["citations"][0]["title"], "群聊讨论 · 负责人核准")
        self.assertEqual(qa["citations"][0]["body"], kit_rule)

    def test_owner_can_reject_discussion_card(self):
        self.assertTrue(enqueue_message(self.db, event()))
        self.assertTrue(process_message(self.db, self.client))
        _, card, _ = self.client.send_review_card.call_args.args
        actions = [
            button["value"]
            for block in card["elements"]
            if block["tag"] == "action"
            for button in block["actions"]
            if "value" in button
        ]
        reject_value = next(v for v in actions if v["action"] == "reject_feishu_discussion")

        notify = Event()
        rejected = _card_response(self.db, notify, "ou_owner", reject_value, None, None)
        self.assertEqual(rejected["toast"]["type"], "success")
        self.assertEqual(rejected["card"]["data"]["header"]["template"], "grey")
        row = self.db.execute(
            "SELECT state, published_ref FROM raw_candidates WHERE id=?", (reject_value["candidate"],)
        ).fetchone()
        self.assertEqual((row["state"], row["published_ref"]), ("rejected", None))
