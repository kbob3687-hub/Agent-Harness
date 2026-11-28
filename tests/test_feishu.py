"""Verify Feishu callbacks, paragraph evidence and business-date publication."""

from base64 import b64encode
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from agent_harness.feishu import (
    COMMENT, EDIT, FeishuClient, FeishuError, bind, change_for_review, enqueue,
    process_next, recent_changes, stage_review,
)
from agent_harness.feishu_webhook import PATH, _socket_dispatcher, create_server, verify_callback
from agent_harness.feishu_bot import UNAVAILABLE, enqueue_message, group_answer, process_message
from agent_harness.feishu_rules import approve_from_card, send_due_cards, stage_changes
from agent_harness.harness import Harness, execute, instant


URL = "https://demo.feishu.cn/docx/qinghe_doc"
BEFORE = "青禾普通场次的现场物料采购，每场上限 300 元。加急场次单独核准，本条不规定其金额。"
AFTER = BEFORE.replace("300", "360")
EFFECTIVE = "2026-11-29T09:30:00+08:00"
QUESTION = "今天每场能报多少？"


def event(event_id, *, kind=EDIT, at="2026-11-28T15:00:00+08:00", doc="qinghe_doc",
          who=("ou_lin", "ou_zhou")):
    timestamp = str(int(datetime.fromisoformat(at).timestamp() * 1000))
    header = dict(event_id=event_id, event_type=kind, create_time=timestamp, token="secret")
    body = dict(file_type="docx", file_token=doc)
    if kind == COMMENT:
        body = dict(
            comment_id="comment-1", reply_id="reply-1", visibility="partial",
            notice_meta=dict(body, from_user_id={"open_id": "ou_lin"},
                             to_user_id={"open_id": "ou_zhou"}, notice_type="add_reply"),
        )
    else:
        body["operator_id_list"] = [{"open_id": value} for value in who]
    return {"schema": "2.0", "header": header, "event": body}


class DemoClient:
    def __init__(self):
        self.revision = 1
        self.observed = instant("2026-11-28T14:00:00+08:00")
        self.blocks = {"heading": "青禾补贴通知", "kit": BEFORE, "old": "旧段落"}
        self.calls = []
        self.fail = False

    def snapshot(self, document, since=None):
        self.calls.append(("snapshot", document, since))
        if self.fail:
            raise FeishuError("temporary")
        return self.revision, "青禾补贴通知", self.observed, None if self.revision == since else self.blocks

    def subscribe(self, document):
        self.calls.append(("subscribe", document))

    def edit(self, *, revision=2, observed="2026-11-28T15:01:00+08:00"):
        self.revision = revision
        self.observed = instant(observed)
        self.blocks = {"heading": "青禾补贴通知", "kit": AFTER, "new": "新增段落"}


class FeishuFlowTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "test.sqlite"
        self.db = self.enterContext(closing(sqlite3.connect(self.database)))
        self.harness = Harness(self.db)
        self.run_command("ingest")
        self.client = DemoClient()
        self.assertEqual(bind(self.harness, "q_owner", "qinghe", URL, self.client)["revision"], 1)
        self.enterContext(patch.dict("os.environ", {
            "FEISHU_OPERATOR_NAMES": '{"ou_lin":"林岚","ou_zhou":"周宁"}',
            "FEISHU_ACTOR_OPEN_IDS": '{"dual":"ou_zhou"}',
        }))

    def run_command(self, command, **args):
        return execute(self.db, self.harness, command, **args)["result"]

    def ask(self, question, at, actor="dual", mode="template"):
        return self.run_command("ask", actor=actor, workspace="qinghe", as_of=at,
                                question=question, mode=mode)

    def drain(self):
        with self.db:
            self.db.execute("UPDATE feishu_events SET ready_at=0 WHERE processed=0")
        return process_next(self.db, self.client)

    def start_receiver(self):
        notify = Event()
        server = create_server(("127.0.0.1", 0), self.database, notify, "secret")
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server.server_port, notify

    def post(self, port, payload, path=PATH):
        with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as conn:
            conn.request("POST", path, json.dumps(payload))
            with conn.getresponse() as response:
                return response.status, json.load(response)

    def test_qinghe_callback_to_publication_and_business_switch(self):
        original = execute(
            self.db, self.harness, "ask", actor="dual", workspace="qinghe",
            question=QUESTION, as_of=EFFECTIVE, mode="template",
        )
        ticket = self.run_command(
            "feedback", actor="dual", run_id=original["run_id"],
            kind="outdated", proposal="每场上限可能改为360元",
        )["ticket"]
        port, notify = self.start_receiver()
        self.assertEqual(self.post(port, dict(type="url_verification", token="secret", challenge="check")),
                         (200, {"challenge": "check"}))
        self.client.edit()
        callback = event("edit-1")
        self.assertEqual(self.post(port, callback), (200, {}))
        self.assertTrue(notify.is_set())
        self.assertEqual(self.post(port, callback), (200, {}))
        self.assertEqual(self.post(port, event("comment-1", kind=COMMENT)), (200, {}))
        pending = self.ask(QUESTION, EFFECTIVE)
        self.assertEqual(pending["amount"], 300)
        self.assertTrue(pending["outdated_feedback_pending"])
        self.assertTrue(self.drain())
        self.assertFalse(self.drain())
        self.assertEqual(self.client.calls, [
            ("snapshot", "qinghe_doc", None), ("subscribe", "qinghe_doc"),
            ("snapshot", "qinghe_doc", 1),
        ])
        question = "昨天下午青禾补贴通知谁改了哪一段？"
        history = self.ask(question, "2026-11-29T10:00:00+08:00", mode="auto")
        self.assertEqual({item["kind"] for item in history["changes"]}, {"modified", "added", "deleted"})
        changed = next(item for item in history["changes"] if item["block_id"] == "kit")
        self.assertEqual((changed["before"], changed["after"], changed["url"]), (BEFORE, AFTER, URL))
        self.assertEqual(changed["attribution"], "unconfirmed")
        self.assertEqual([op["display"] for op in changed["operators"]], ["林岚", "周宁"])
        self.assertEqual([e["event_id"] for e in changed["events"]], ["edit-1"])
        self.assertEqual(history["comments"][0]["comment"]["comment_id"], "comment-1")
        self.assertEqual(self.ask(question, EFFECTIVE, actor="q_reader")["comments"], [])
        self.assertEqual(self.ask(question, EFFECTIVE, actor="y_reader")["status"], "deny")
        self.assertEqual(self.ask(QUESTION, EFFECTIVE)["amount"], 300)

        class Extractor:
            def extract(self, text, projects):
                if text != f"青禾补贴通知\n\n{AFTER}" or set(projects) != {"qinghe"}:
                    raise AssertionError("抽取收到非变更段落内容")
                return {"claims": [{"quote": AFTER, "project": "qinghe"},
                                   {"quote": "青禾补贴通知", "project": "qinghe"}]}, {}

        self.assertIsNone(change_for_review(self.harness, "y_reader", changed["id"]))
        row = change_for_review(self.harness, "dual", changed["id"])
        candidate, = stage_review(self.harness, "dual", row, Extractor())["result"]["candidates"]
        self.assertEqual(stage_review(self.harness, "dual", row)["result"]["candidates"], [candidate])
        approval = dict(candidate=candidate, family="kit", effective_from=EFFECTIVE,
                        rule_text=AFTER, amount=360, unit="场")
        self.assertEqual(self.run_command("review_approve", actor="dual", **approval)["status"], "deny")
        approved = self.run_command("review_approve", actor="q_owner", **approval)
        self.assertEqual(approved["replaces"], "Q01#kit")
        self.assertEqual(self.ask(QUESTION, EFFECTIVE)["amount"], 300)
        publish = dict(candidate=candidate, revision=approved["revision"])
        self.assertEqual(self.run_command("review_publish", actor="y_owner", **publish)["status"], "deny")
        self.assertTrue(self.ask(QUESTION, EFFECTIVE)["outdated_feedback_pending"])
        self.assertEqual(self.run_command("review_publish", actor="q_owner", **publish)["status"], "published")
        self.assertEqual(self.ask(QUESTION, "2026-11-29T09:29:59+08:00")["amount"], 300)
        current = self.ask(QUESTION, EFFECTIVE)
        self.assertEqual(current["amount"], 360)
        self.assertNotIn("outdated_feedback_pending", current)
        self.assertEqual(
            self.db.execute("SELECT status FROM tickets WHERE id=?", (ticket,)).fetchone()["status"],
            "resolved",
        )
        updated = self.ask(question, EFFECTIVE)
        review = next(item for item in updated["changes"] if item["block_id"] == "kit")["review"][0]
        self.assertEqual(review["published_by"], "q_owner")
        self.assertEqual(review["effective_from"], instant(EFFECTIVE))

    def test_sdk_event_reaches_project_change_feed(self):
        try:
            import lark_oapi
        except ModuleNotFoundError:
            self.skipTest("需要 requirements-feishu.txt 中的飞书长连接 SDK")
        notify = Event()
        dispatcher = _socket_dispatcher(lark_oapi, self.database, notify, "cli_demo")
        self.client.edit()
        callback = event("socket-edit")
        callback["header"]["app_id"] = "cli_other"
        dispatcher.do_without_validation(json.dumps(callback).encode())
        self.assertFalse(notify.is_set())
        callback["header"]["app_id"] = "cli_demo"
        dispatcher.do_without_validation(json.dumps(callback).encode())
        dispatcher.do_without_validation(json.dumps(callback).encode())
        self.assertTrue(notify.is_set())
        feed = recent_changes(self.harness, "q_reader", "qinghe")
        self.assertEqual(feed["pending_events"], 1)
        self.assertEqual(feed["changes"], [])
        self.assertTrue(self.drain())
        feed = recent_changes(self.harness, "q_reader", "qinghe")
        change = next(item for item in feed["changes"] if item["block_id"] == "kit")
        self.assertEqual((change["before"], change["after"]), (BEFORE, AFTER))
        self.assertEqual(change["events"][0]["event_id"], "socket-edit")
        self.assertEqual(feed["documents"][0]["revision"], 2)
        self.assertEqual(feed["pending_events"], 0)
        self.assertIsNone(recent_changes(self.harness, "y_reader", "qinghe"))
        stage_changes(self.harness)
        candidate = self.db.execute(
            "SELECT candidate FROM feishu_rule_reviews WHERE family='kit'"
        ).fetchone()[0]
        action = {
            "schema": "2.0",
            "header": {"event_id": "approve-card", "event_type": "card.action.trigger",
                       "app_id": "cli_demo", "create_time": "1795863600000"},
            "event": {"operator": {"open_id": "ou_lin"}, "action": {"value": {
                "action": "approve_feishu_rule", "candidate": candidate, "revision": 0,
            }}},
        }
        with patch.dict("os.environ", {"FEISHU_ACTOR_OPEN_IDS": '{"q_owner":"ou_lin"}'}):
            response = dispatcher.do_without_validation(json.dumps(action).encode())
        self.assertEqual(response.toast.type, "success")
        self.assertEqual(response.card.type, "raw")

    def test_group_question_uses_authorized_project_and_deduplicates(self):
        try:
            from fastapi.testclient import TestClient
            from agent_harness import web_api
        except ImportError:
            self.skipTest("需要工作台的 FastAPI 与 HTTP 测试依赖")

        payload = {
            "event": {
                "sender": {"sender_type": "user"},
                "message": {
                    "message_id": "om_test", "chat_id": "oc_test", "chat_type": "group",
                    "message_type": "text", "content": json.dumps({"text": "@_user_1 今天每场能报多少？"}),
                    "mentions": [{"key": "@_user_1", "id": {"open_id": "ou_bot"}}],
                },
            },
        }
        from contextlib import nullcontext
        from io import BytesIO
        from urllib.parse import urlsplit
        from unittest.mock import Mock

        client = Mock()
        self.enterContext(patch.object(web_api, "DB_PATH", self.database))
        self.enterContext(patch.dict("os.environ", {
            "FEISHU_GROUP_ID": "oc_test", "FEISHU_BOT_OPEN_ID": "ou_bot",
            "FEISHU_GROUP_API_TOKEN": "test-bridge", "FEISHU_GROUP_SHARED_DOCS": "Q01",
            "FEISHU_GROUP_QA_URL": "http://127.0.0.1:8000/api/ask",
            "FEISHU_WORKBENCH_URL": "https://demo.example/workbench/",
        }))
        clock = self.enterContext(patch("agent_harness.feishu_bot.datetime", wraps=datetime))
        clock.now.return_value = datetime.fromisoformat("2026-11-29T09:29:59+08:00")
        api = self.enterContext(TestClient(web_api.app))
        headers = {"X-Feishu-Group-Id": "oc_test", "X-Feishu-Group-Token": "test-bridge"}
        req = dict(actor="q_owner", workspace="qinghe", mode="bare", as_of="2020-01-01", question=QUESTION)

        def backend(request, timeout):
            self.assertEqual(request.full_url, "http://127.0.0.1:8000/api/ask")
            resp = api.post("/api/ask", content=request.data, headers=dict(request.header_items()))
            self.assertEqual(resp.status_code, 200)
            return nullcontext(BytesIO(resp.content))

        self.enterContext(patch("agent_harness.feishu_bot.urlopen", side_effect=backend))
        self.assertEqual(api.post("/api/ask", headers={"X-Feishu-Group-Id": "oc_test"}, json=req).status_code, 403)
        self.assertEqual(api.post("/api/ask", headers=headers, json=req).json()["result"]["amount"], 300)
        message = payload["event"]["message"]
        self.assertFalse(enqueue_message(self.db, {"event": {"sender": {"sender_type": "user"},
                           "message": dict(message, chat_id="oc_other")}}))
        self.assertFalse(enqueue_message(self.db, {"event": {"sender": {"sender_type": "user"},
                           "message": dict(message, mentions=[{"key": "@_user_1", "id": {"open_id": "ou_other"}}])}}))
        self.assertTrue(enqueue_message(self.db, payload))
        self.assertFalse(enqueue_message(self.db, payload))
        self.assertTrue(process_message(self.db, client))
        self.assertFalse(process_message(self.db, client))
        client.reply_card.assert_called_once()
        message_id, card = client.reply_card.call_args.args
        self.assertEqual(message_id, "om_test")
        self.assertIn("300", card["header"]["title"]["content"])
        self.assertIn("适用时间", card["elements"][1]["text"]["content"])
        self.assertIn("青禾线下活动执行手册", card["elements"][2]["text"]["content"])
        self.assertNotIn("Q01#kit", json.dumps(card, ensure_ascii=False))
        self.assertNotIn(URL, json.dumps(card, ensure_ascii=False))
        self.assertNotIn("change=", card["elements"][-1]["actions"][0]["url"])

        self.client.edit()
        enqueue(self.db, event("edit-for-card"))
        self.assertTrue(self.drain())
        change = next(item["id"] for item in recent_changes(self.harness, "q_reader", "qinghe")["changes"]
                      if item["block_id"] == "kit")
        row = change_for_review(self.harness, "q_reader", change)
        candidate, = stage_review(self.harness, "q_reader", row)["result"]["candidates"]
        approved = self.run_command("review_approve", actor="q_owner", candidate=candidate, family="kit",
                                    effective_from=EFFECTIVE, rule_text=AFTER, amount=360, unit="场")
        self.run_command("review_publish", actor="q_owner", candidate=candidate, revision=approved["revision"])
        self.assertEqual(api.post("/api/ask", headers=headers, json=req).json()["result"]["amount"], 300)
        clock.now.return_value = datetime.fromisoformat(EFFECTIVE)
        self.assertEqual(api.post("/api/ask", headers=headers, json=req).json()["result"]["answer"], UNAVAILABLE)
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01,docx:qinghe_doc,Y01"}):
            for question in ("云帆每场能报多少？", "昨天下午青禾补贴通知谁改了哪一段？"):
                reply = api.post("/api/ask", headers=headers, json=dict(req, question=question)).json()
                self.assertEqual(reply["result"]["answer"], UNAVAILABLE)
                self.assertEqual(reply["result"]["citations"], [])
            message["message_id"] = "om_after"
            self.assertTrue(enqueue_message(self.db, payload))
            self.assertTrue(process_message(self.db, client))
        card = client.reply_card.call_args.args[1]
        self.assertIn("360", card["header"]["title"]["content"])
        self.assertIn("2026-11-29 09:30", card["elements"][1]["text"]["content"])
        button = card["elements"][-1]["actions"][0]
        self.assertIn("Diff 与审批详情", button["text"]["content"])
        target = urlsplit(button["url"])
        self.assertEqual(target.path, "/workbench/")
        self.assertEqual(target.fragment, f"feishu-change-{change}")
        self.assertIn(f"change={change}", target.query)
        with self.db:
            batch = self.db.execute(
                """INSERT INTO feishu_batches(document,from_revision,to_revision,from_observed,to_observed)
                   VALUES('qinghe_doc',2,3,'2026-11-28T15:01:00+08:00','2026-11-29T15:01:00+08:00')""",
            ).lastrowid
            self.db.executemany(
                "INSERT INTO feishu_changes(batch,block_id,kind,after) VALUES(?,?,'added','后来补充的内容')",
                [(batch, f"new_{index}") for index in range(20)],
            )
        latest = api.get("/api/feishu/changes", params={"actor": "q_reader", "workspace": "qinghe"})
        self.assertNotIn(change, [item["id"] for item in latest.json()["changes"]])
        detail = api.get("/api/feishu/changes", params={"actor": "q_reader", "workspace": "qinghe", "change": change})
        evidence, = detail.json()["changes"]
        self.assertEqual((evidence["id"], evidence["before"], evidence["after"]), (change, BEFORE, AFTER))
        self.assertEqual(evidence["review"][0]["published_by"], "q_owner")
        denied = api.get("/api/feishu/changes", params={"actor": "y_reader", "workspace": "qinghe", "change": change})
        self.assertEqual(denied.status_code, 403)

    def test_live_rule_review_and_new_topic(self):
        class Cards:
            def __init__(self):
                self.notifications = []
                self.replies = []

            def send_review_card(self, owner, card, key):
                self.notifications.append((owner, card, key))

            def reply_card(self, message_id, card):
                self.replies.append(card)

        cards = Cards()
        rule = "物料运输的自驾停车费凭电子发票报销，每车上限 15 元。"
        self.client.edit()
        self.client.blocks = {"kit": AFTER, "parking": rule}
        self.assertTrue(enqueue(self.db, event("edit-rules")))
        self.assertTrue(self.drain())
        manual = change_for_review(self.harness, "q_owner", 1)
        manual_id = stage_review(self.harness, "q_owner", manual)["result"]["candidates"][0]

        def group_question(message_id, question):
            payload = {"event": {"sender": {"sender_type": "user"}, "message": {
                "message_id": message_id, "chat_id": "oc_test", "chat_type": "group",
                "message_type": "text", "content": json.dumps({"text": "@_user_1 " + question}),
                "mentions": [{"key": "@_user_1", "id": {"open_id": "ou_bot"}}],
            }}}
            self.assertTrue(enqueue_message(self.db, payload))
            self.assertTrue(process_message(self.db, cards))
            return json.dumps(cards.replies[-1], ensure_ascii=False)

        def button(card):
            return card["elements"][-1]["actions"][0]["value"]

        with patch.dict("os.environ", {
            "FEISHU_ACTOR_OPEN_IDS": '{"q_owner":"ou_lin","dual":"ou_zhou"}',
            "FEISHU_GROUP_ID": "oc_test", "FEISHU_BOT_OPEN_ID": "ou_bot",
            "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:qinghe_doc",
            "FEISHU_WORKBENCH_URL": "https://demo.example/workbench/",
        }), patch("agent_harness.feishu_bot._ask_backend",
                  side_effect=lambda _, question: group_answer(self.harness, question)):
            stage_changes(self.harness)
            stage_changes(self.harness)
            send_due_cards(self.harness, cards)
            send_due_cards(self.harness, cards)
            self.assertEqual(len(cards.notifications), 2)
            self.assertTrue(all(owner == "ou_lin" for owner, _, _ in cards.notifications))
            kit = next(button(card) for _, card, _ in cards.notifications
                       if "360" in card["elements"][0]["text"]["content"])
            parking = next(button(card) for _, card, _ in cards.notifications
                           if "停车" in card["elements"][0]["text"]["content"])
            self.assertEqual(kit["candidate"], manual_id)
            with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01"}):
                restricted = group_question("om_restricted", QUESTION)
                self.assertIn("300", restricted)
                self.assertNotIn("360", restricted)
                self.assertNotIn(URL, restricted)
            dual = group_question("om_dual", QUESTION)
            for text in ("300", "360", "林岚", "待负责人核准", URL):
                self.assertIn(text, dual)
            self.assertNotIn("Q01#kit", dual)
            self.assertIn("feishu-change-1", dual)
            self.assertIn("没有查到已生效", group_question("om_pending", "停车费怎么报销？"))
            self.assertIn("15 元", group_question("om_pending_kit", "物料运输的停车费怎么报销？"))
            self.assertEqual(approve_from_card(self.db, "ou_zhou", kit)["toast"]["type"], "error")
            self.assertEqual(approve_from_card(self.db, "ou_lin", kit)["toast"]["type"], "success")
            self.assertEqual(approve_from_card(self.db, "ou_lin", kit)["toast"]["type"], "info")
            self.assertNotIn("待负责人核准", group_question("om_approved", QUESTION))
            self.assertIn("360", cards.replies[-1]["elements"][0]["text"]["content"])

            self.client.edit(revision=3)
            self.client.blocks = {"kit": AFTER, "parking": rule.replace("15", "25")}
            self.assertTrue(enqueue(self.db, event("edit-parking", at="2026-11-28T15:02:00+08:00")))
            self.assertTrue(self.drain())
            stage_changes(self.harness)
            self.assertEqual(approve_from_card(self.db, "ou_lin", parking)["toast"]["type"], "error")
            send_due_cards(self.harness, cards)
            latest = button(cards.notifications[-1][1])
            self.assertEqual(approve_from_card(self.db, "ou_lin", latest)["toast"]["type"], "success")
            reply = group_question("om_parking", "物料运输的停车费怎么报销？")
            self.assertIn("25 元", reply)
            self.assertIn(URL, reply)
            self.assertNotIn("#feishurule", reply)

    def test_retry_late_events_and_time_and_document_filters(self):
        port, _ = self.start_receiver()
        bad = event("bad")
        bad["header"]["token"] = "wrong"
        self.assertEqual(self.post(port, bad)[0], 403)
        self.assertEqual(self.post(port, event("edit-foreign", doc="unknown"))[0], 200)
        self.assertTrue(enqueue(self.db, event("edit-1", who=("ou_lin",))))
        self.client.fail = True
        self.assertTrue(self.drain())
        row = self.db.execute("SELECT * FROM feishu_events").fetchone()
        self.assertEqual((row["processed"], row["attempts"], row["last_error"]), (0, 1, "temporary"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_changes").fetchone()[0], 0)
        self.client.fail = False
        self.client.edit()
        self.assertTrue(self.drain())
        self.assertTrue(enqueue(self.db, event("edit-late", at="2026-11-28T14:59:00+08:00", who=("ou_zhou",))))
        self.assertTrue(self.drain())
        filters = dict(actor="dual", workspace="qinghe", document=URL,
                       start="2026-11-28T14:58:00+08:00", end="2026-11-28T15:00:00+08:00")
        found = self.run_command("feishu_history", **filters)["changes"]
        self.assertEqual(len(found), 3)
        self.assertEqual([op["display"] for op in found[0]["operators"]], ["周宁", "林岚"])
        self.assertEqual(self.run_command("feishu_history", **dict(filters, document="unknown"))["changes"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_batches").fetchone()[0], 1)

    def test_failed_diff_write_preserves_baseline_and_pending_event(self):
        self.client.edit()
        self.assertTrue(enqueue(self.db, event("edit-transaction")))
        with self.db:
            self.db.execute(
                """CREATE TRIGGER fail_feishu_diff BEFORE INSERT ON feishu_changes
                   BEGIN SELECT RAISE(ABORT,'test rollback'); END"""
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "test rollback"):
            self.drain()
        self.assertEqual(self.db.execute("SELECT revision FROM feishu_documents").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_batches").fetchone()[0], 0)
        self.assertEqual(self.db.execute("SELECT processed FROM feishu_events").fetchone()[0], 0)
        self.db.execute("DROP TRIGGER fail_feishu_diff")
        self.assertTrue(self.drain())
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_changes").fetchone()[0], 3)


class FeishuClientTests(unittest.TestCase):
    def test_blocks_are_paged_at_one_revision_and_text_runs_are_joined(self):
        client = FeishuClient(None, None, "access-token")

        def request(path, *, query=None, token=None):
            self.assertEqual(token, "access-token")
            if not path.endswith("/blocks"):
                return {"data": {"document": {"revision_id": 7, "title": "补贴通知"}}}
            self.assertEqual(query["document_revision_id"], 7)
            if query.get("page_token") is None:
                return {"data": {"items": [{"block_id": "root", "page": {}}, {
                    "block_id": "rule", "text": {"elements": [
                        {"text_run": {"content": "每场上限 "}}, {"text_run": {"content": "300 元。"}},
                    ]},
                }], "has_more": True, "page_token": "next"}}
            self.assertEqual(query["page_token"], "next")
            return {"data": {"items": [{"block_id": "heading", "heading1": {
                "elements": [{"text_run": {"content": "现场物料"}}],
            }}], "has_more": False}}

        with patch.object(client, "_request", side_effect=request) as mock:
            revision, _, _, blocks = client.snapshot("demo")
            self.assertEqual(revision, 7)
            self.assertEqual(blocks, {"rule": "每场上限 300 元。", "heading": "现场物料"})
            self.assertEqual(mock.call_count, 3)
            self.assertIsNone(client.snapshot("demo", since=7)[3])
            self.assertEqual(mock.call_count, 4)

    def test_encrypted_callback_verifies_signature_and_token(self):
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.padding import PKCS7
        except ImportError:
            self.skipTest("cryptography is optional for encrypted callbacks")
        key = "test-encrypt-key"
        iv = bytes(range(16))
        payload = event("signed-edit")
        payload["header"]["app_id"] = "cli_test"
        encryptor = Cipher(algorithms.AES(sha256(key.encode()).digest()), modes.CBC(iv)).encryptor()
        pad = PKCS7(128).padder()
        ciphertext = encryptor.update(pad.update(json.dumps(payload).encode()) + pad.finalize())
        encoded = b64encode(iv + ciphertext + encryptor.finalize()).decode()
        raw = json.dumps({"encrypt": encoded}).encode()
        stamp, nonce = "12345", "abc"
        headers = {
            "X-Lark-Request-Timestamp": stamp,
            "X-Lark-Request-Nonce": nonce,
            "X-Lark-Signature": sha256((stamp + nonce + key).encode() + raw).hexdigest(),
        }
        self.assertEqual(verify_callback(raw, headers, "secret", key, "cli_test"), (payload, None))
        with self.assertRaises(PermissionError):
            verify_callback(raw, headers, "wrong", key, "cli_test")
        with self.assertRaises(PermissionError):
            verify_callback(raw, dict(headers, **{"X-Lark-Signature": "wrong"}), "secret", key)


if __name__ == "__main__":
    unittest.main()
