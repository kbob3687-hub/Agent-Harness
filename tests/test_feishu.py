"""Verify Feishu callbacks, paragraph evidence and business-date publication."""

from base64 import b64encode
from contextlib import closing
from datetime import datetime
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import re
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from agent_harness.feishu import (
    COMMENT, EDIT, FeishuClient, FeishuError, bind, change_for_review, classify_baseline, enqueue,
    process_next, recent_changes, stage_review,
)
from agent_harness.feishu_webhook import PATH, _card_response, _socket_dispatcher, create_server, verify_callback
from agent_harness.feishu_bot import (
    UNAVAILABLE, _card, enqueue_message, group_answer, is_capture_command, is_help_command,
    process_message, select_clarify_project,
)
from agent_harness.feishu_rules import (
    approval_card, approve_from_card, reject_from_card, send_due_cards, stage_changes,
)
from agent_harness.feishu_feedback import (
    decide, decide_from_card, feedback_action, notify_decisions, process_feedback,
    send_owner_feedback_cards, verify_evidence,
)
from agent_harness.harness import Harness, execute, instant, tokens
from agent_harness.model_client import ChatModel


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


class GroupModel:
    """Deterministic provider for transport, review and publication integration tests."""
    def close(self):
        pass

    @staticmethod
    def _summary(row):
        body = row["body"]
        amount = int(re.search(r"(\d+)\s*元", body)[1])
        unit = "车" if "停车费" in body else "场"
        return dict(status="answer", answer=f"上限为 {amount} 元/{unit}。", topic_ref=row["ref"],
                    citations=[row["ref"]], quotes=[dict(ref=row["ref"], quote=body)],
                    amount=amount, unit=unit)

    def generate(self, trace, context, evidence):
        parking = "停车费" in context["question"]
        row = next((row for row in evidence if ("停车费" in row["body"] if parking
                                                else row["ref"].endswith("#kit"))), None)
        if row is None:
            return dict(status="need_evidence", answer="依据不足。", citations=[]), None
        return self._summary(row), None

    def next_turn(self, trace, messages, evidence_ids, tools_enabled):
        context = json.loads(messages[1]["content"])
        question = context["question"]
        if tools_enabled in ("search_docs", "supplement_search"):
            name, args = tools_enabled, {"query": question}
        elif messages[-1]["role"] == "tool" and "body" in (row := json.loads(messages[-1]["content"])):
            return self._summary(row), [], None
        else:
            clues = (json.loads(messages[-1]["content"]).get("clues", [])
                     if messages[-1]["role"] == "tool" else context["initial_clues"])
            target = next((c for c in clues if ("停车费" in c["snippet"] if "停车费" in question
                                                else c["ref"].endswith("#kit"))), None)
            if not target:
                return dict(status="need_evidence", answer="依据不足。", citations=[]), [], None
            name, args = "read_clause_context", {"ref": target["ref"]}
        calls = [dict(id="call", type="function", function=dict(name=name, arguments=json.dumps(args)))]
        trace.log("model_output", tool_calls=calls)
        return None, calls, None


class FeishuFlowTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "test.sqlite"
        self.db = self.enterContext(closing(sqlite3.connect(self.database)))
        self.harness = Harness(self.db)
        self.run_command("ingest")
        self.enterContext(patch.dict("os.environ", {"FEISHU_GROUP_API_KEY": "unit-test"}))
        self.enterContext(patch("agent_harness.feishu_bot.ToolCallingChatModel.connect", side_effect=lambda _: GroupModel()))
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

    def test_binding_indexes_initial_text_once_and_preserves_scope(self):
        from agent_harness.feishu_bot import group_answer

        first = bind(self.harness, "q_owner", "qinghe", URL, self.client)
        second = bind(self.harness, "q_owner", "qinghe", URL, self.client)
        self.assertEqual(first, second)
        self.assertEqual(first["indexed_blocks"], 3)
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_indexed_sources").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM feishu_changes").fetchone()[0], 0)
        question = "查原文：旧段落"
        fields = dict(workspace="qinghe", as_of="2026-11-22T10:00:00+08:00", question=question)
        answer = self.run_command("ask", actor="q_reader", **fields)
        self.assertTrue(answer["reference_only"])
        self.assertIn("旧段落", answer["answer"])
        self.assertEqual(self.run_command("ask", actor="y_reader", **fields)["status"], "deny")
        self.assertEqual(self.run_command("ask", actor="q_reader", release="R0", **fields)["citations"], [])
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01"}):
            self.assertNotIn("旧段落", group_answer(self.harness, question)["answer"])
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "docx:qinghe_doc"}):
            result = group_answer(self.harness, question)
            self.assertTrue(result["reference_only"])
            self.assertEqual(result["citations"][0]["url"], URL)
            self.assertIsNone(result["feedback"])

    def test_classification_and_confirmed_deletion_leave_prior_release_replayable(self):
        from datetime import datetime, timedelta, timezone
        from agent_harness.harness import instant
        from agent_harness.hybrid import _pool

        h = self.harness
        baseline = h._release()["name"]
        effective = instant((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
        at = instant(datetime.now(timezone.utc).isoformat())

        def rows(release):
            result, _, _ = _pool(h, "q_owner", h._release(release), "qinghe", at)
            return {row["ref"]: (row["source_type"], row["body"]) for row in result}

        original = rows(baseline)
        classified = classify_baseline(h, "q_owner", URL, 1, "sop", effective)["release"]
        self.assertNotEqual(baseline, classified)
        self.assertEqual(rows(baseline), original)
        signed = rows(classified)
        self.assertTrue(any(kind == "sop" and "旧段落" in body for kind, body in signed.values()))
        before = self.db.execute("SELECT body FROM feishu_blocks WHERE document='qinghe_doc' AND block_id='kit'").fetchone()[0]
        with self.db:
            batch = self.db.execute("""INSERT INTO feishu_batches(document,from_revision,to_revision,from_observed,to_observed)
                                     VALUES('qinghe_doc',1,2,?,?)""", (effective, at)).lastrowid
            self.db.execute("INSERT INTO feishu_changes(batch,block_id,kind,before) VALUES(?, 'kit', 'deleted', ?)",
                            (batch, before))
        stage_changes(h)
        candidate, family, target = self.db.execute(
            """SELECT a.id,r.family,json_extract(a.extraction,'$.target_ref')
               FROM feishu_rule_reviews r JOIN raw_candidates a ON r.candidate=a.id"""
        ).fetchone()
        self.assertIn(target, rows(None))
        approved = self.run_command("review_approve", actor="q_owner", candidate=candidate, family=family,
                                    effective_from=at, operation="withdraw", replaces=target)
        published = self.run_command("review_publish", actor="q_owner", candidate=candidate,
                                     revision=approved["revision"])
        self.assertEqual(published["withdrawn_ref"], target)
        self.assertNotIn(target, rows(None))
        self.assertEqual(rows(classified), signed)
        self.assertEqual(rows(baseline), original)

    def test_rebind_indexes_legacy_baseline_even_if_subscription_fails(self):
        doc = "old_doc"
        url = "https://example.feishu.cn/docx/" + doc
        with self.db:
            self.db.execute("INSERT INTO feishu_documents VALUES(?,?,?,?,?,?)",
                            (doc, "qinghe", "旧绑定文档", url, 12, self.client.observed))
            self.db.execute("INSERT INTO feishu_blocks VALUES(?,?,?,?)",
                            (doc, "saved", 0, "旧绑定中已存的北门交接"))
        with patch.object(self.client, "subscribe", side_effect=FeishuError("missing scope")):
            result = bind(self.harness, "q_owner", "qinghe", url, self.client)
        self.assertEqual(result["indexed_blocks"], 1)
        self.assertFalse(result["subscribed"])
        self.assertIn("旧绑定中已存的北门交接",
                      self.ask("查原文：北门交接", self.client.observed)["answer"])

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
                        rule_text=AFTER, amount=360, unit="场", replaces="Q01#kit")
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
        with self.db:
            self.db.execute(
                """INSERT INTO feishu_bot_messages(message_id,chat_id,question,status,ready_at)
                   VALUES('om_sdk_feedback','oc_test',?,'sent',0)""", (QUESTION,),
            )
            self.db.execute("INSERT INTO feishu_answer_context VALUES('om_sdk_feedback','Q01#kit','Q01')")
        action["event"]["context"] = {"open_chat_id": "oc_test"}
        action["event"]["action"] = {
            "value": {"action": "submit_rule_feedback", "message_id": "om_sdk_feedback"},
            "form_value": {"correction": "400 元/场", "evidence": "测试会议"},
        }
        with patch.dict("os.environ", {"FEISHU_GROUP_ID": "oc_test"}):
            response = dispatcher.do_without_validation(json.dumps(action).encode())
        self.assertEqual(response.toast.type, "success")
        self.assertEqual(self.db.execute("SELECT evidence FROM feishu_feedback").fetchone()[0], "测试会议")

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
        self.assertIn("**300 元/场**", card["elements"][1]["text"]["content"])
        self.assertIn("适用时间", card["elements"][0]["text"]["content"])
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
                                    effective_from=EFFECTIVE, rule_text=AFTER, amount=360, unit="场",
                                    replaces="Q01#kit")
        self.run_command("review_publish", actor="q_owner", candidate=candidate, revision=approved["revision"])
        self.assertEqual(api.post("/api/ask", headers=headers, json=req).json()["result"]["amount"], 300)
        clock.now.return_value = datetime.fromisoformat(EFFECTIVE)
        self.assertEqual(api.post("/api/ask", headers=headers, json=req).json()["result"]["citations"], [])
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01,docx:qinghe_doc,Y01"}):
            for question in ("云帆每场能报多少？", "昨天下午青禾补贴通知谁改了哪一段？"):
                reply = api.post("/api/ask", headers=headers, json=dict(req, question=question)).json()
                self.assertEqual(reply["result"]["answer"], UNAVAILABLE if "昨天下午" in question else
                                 "当前群未授权或未绑定【云帆】项目资料，无法确认云帆规则。")
                self.assertEqual(reply["result"]["citations"], [])
            message["message_id"] = "om_after"
            self.assertTrue(enqueue_message(self.db, payload))
            self.assertTrue(process_message(self.db, client))
        card = client.reply_card.call_args.args[1]
        self.assertIn("**360 元/场**", card["elements"][1]["text"]["content"])
        self.assertIn("2026-11-29 09:30", card["elements"][0]["text"]["content"])
        button = next(action for action in card["elements"][-1]["actions"]
                      if "Diff 与 Trace" in action["text"]["content"])
        self.assertIn("Diff 与 Trace", button["text"]["content"])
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

    def test_group_project_boundary_before_model(self):
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "docx:qinghe_doc"}):
            denied = group_answer(self.harness, "松果周末户外场35度高温能报80元补贴吗")
            self.assertIn("未绑定【松果】", denied["answer"])
            self.assertEqual((denied["pending"], denied["citations"]), ([], []))
            with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "qinghe,songguo"}):
                reply = group_answer(self.harness, "今天每场物料能报多少")
                self.assertIn("青禾还是松果", reply["answer"])

    def test_group_citations_use_origin_and_batch_remaining_titles_in_citation_order(self):
        origin_ref = self.db.execute(
            """SELECT c.ref FROM chunks c JOIN feishu_source_versions v ON v.indexed_doc=c.doc
               WHERE v.document='qinghe_doc' AND c.body=?""", (BEFORE,),
        ).fetchone()[0]
        refs = ["Q02#meal", origin_ref, "Q01#venue"]
        trace = {"result": dict(status="answer", space="qinghe", citations=refs, answer="请参阅原文。"), "events": []}
        batches = []
        resolve = self.harness.doc_titles

        def titles(doc_ids):
            batch = list(doc_ids)
            batches.append(batch)
            return resolve(batch)

        with (patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01,Q02,docx:qinghe_doc"}),
              patch.object(self.harness, "ask", return_value=trace),
              patch.object(self.harness, "doc_titles", side_effect=titles)):
            result = group_answer(self.harness, "青禾现场物料采购要求？")
            self.assertEqual(len(batches), 1)
            self.assertCountEqual(batches[0], ["Q01", "Q02"])
            self.assertEqual([(c["title"], c["url"]) for c in result["citations"]],
                             [(self.harness.docs["Q02"]["title"], None), ("青禾补贴通知", URL),
                              (self.harness.docs["Q01"]["title"], None)])
            refs.append("Y01#print")
            self.assertEqual(group_answer(self.harness, "青禾现场物料采购要求？")["citations"], [])
            self.assertEqual(len(batches), 1)

    def test_explicit_group_comparison_uses_project_evidence_and_shared_advisory(self):
        from unittest.mock import Mock

        songguo_url = "https://demo.feishu.cn/docx/songguo_limits"
        minutes_url = "https://demo.feishu.cn/docx/shared_minutes"
        documents = (
            ("s_owner", "songguo", songguo_url, "sop", "松果现场物料采购每场上限 620 元。"),
            ("q_owner", "qinghe", minutes_url, "minutes",
             "站会结论：现场物料采购按青禾和松果各自的「物料采购」条款执行。"),
        )
        for owner, workspace, url, kind, text in documents:
            client = DemoClient()
            client.blocks = {"rule": text}
            bind(self.harness, owner, workspace, url, client)
            classify_baseline(self.harness, owner, url, client.revision, kind, EFFECTIVE)

        def generate(trace, context, evidence):
            rule = next(item for item in evidence if "上限" in item["body"])
            self.assertIn("「物料采购」", context["question"])
            self.assertNotIn("青禾" if rule["space"] == "songguo" else "松果", context["question"])
            return GroupModel._summary(rule), None

        model = Mock()
        model.generate.side_effect = generate
        self.harness.model = model
        with patch.dict("os.environ", {
            "FEISHU_GROUP_PROJECTS": "qinghe,songguo",
            "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:songguo_limits,docx:shared_minutes",
        }):
            result = group_answer(self.harness, "青禾和松果现场物料采购上限分别多少？")
            self.assertTrue(result["comparison"])
            self.assertRegex(result["answer"], r"【青禾】[^\n]+300")
            self.assertRegex(result["answer"], r"【松果】[^\n]+620")
            self.assertEqual(result["advisory_sources"][0]["url"], minutes_url)
            self.assertIn(songguo_url, {source["url"] for source in result["citations"]})
            model.reset_mock()
            denied = group_answer(self.harness, "青禾和云帆现场物料采购上限分别多少？")
            self.assertIn("未授权", denied["answer"])
            self.assertEqual(denied["citations"], [])
            model.generate.assert_not_called()

    def test_group_answers_current_rules_and_historical_cases_independently(self):
        archive = "https://demo.feishu.cn/docx/archived_review"
        case = "复盘：2025 年青禾场次因加急物料审批遗漏，导致单周超支 2.4 万元。"
        client = DemoClient()
        client.blocks = {"review": case}
        bind(self.harness, "q_owner", "qinghe", archive, client)
        classify_baseline(self.harness, "q_owner", archive, client.revision, "archived", EFFECTIVE)
        clock = self.enterContext(patch("agent_harness.feishu_bot.datetime", wraps=datetime))
        clock.now.return_value = datetime.fromisoformat("2026-11-30T11:51:00+08:00")
        query = "青禾现场物料采购每场上限多少？去年出现过什么踩坑？"
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01,docx:archived_review"}):
            result = group_answer(self.harness, query)
            self.assertEqual(result["amount"], 300)
            self.assertEqual(result["historical_cases"][0]["body"], case)
            self.assertNotIn(archive, [citation["url"] for citation in result["citations"]])
            historical_only = group_answer(self.harness, "青禾去年有哪些历史踩坑？")
            self.assertEqual(historical_only["historical_cases"][0]["url"], archive)
            self.assertEqual(historical_only["citations"], [])
            for question in ("青禾去年打车有什么踩坑？", "青禾前年有什么踩坑？"):
                self.assertEqual(group_answer(self.harness, question)["historical_cases"], [])
        with patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01"}):
            result = group_answer(self.harness, query)
            self.assertEqual(result["amount"], 300)
            self.assertEqual(result["historical_cases"], [])
            self.assertNotIn("2.4 万元", result["answer"])

    def test_group_clarification_resumes_scoped_user_turns_through_api(self):
        from contextlib import nullcontext
        from io import BytesIO
        from unittest.mock import Mock
        try:
            from fastapi.testclient import TestClient
            from agent_harness import web_api
        except ImportError:
            self.skipTest("需要工作台的 FastAPI 与 HTTP 测试依赖")

        self.enterContext(patch.object(web_api, "DB_PATH", self.database))
        self.enterContext(patch.dict("os.environ", {
            "FEISHU_GROUP_ID": "oc_test", "FEISHU_BOT_OPEN_ID": "ou_bot",
            "FEISHU_GROUP_API_TOKEN": "bridge", "FEISHU_GROUP_SHARED_DOCS": "Q01",
            "FEISHU_GROUP_PROJECTS": "qinghe,songguo",
        }))
        api = self.enterContext(TestClient(web_api.app))
        results = {}

        def backend(request, timeout):
            response = api.post("/api/ask", content=request.data, headers=dict(request.header_items()))
            self.assertEqual(response.status_code, 200)
            results[json.loads(request.data)["feishu_message_id"]] = response.json()["result"]
            return nullcontext(BytesIO(response.content))

        self.enterContext(patch("agent_harness.feishu_bot.urlopen", side_effect=backend))
        client = Mock()
        client.reply_card.side_effect = lambda message_id, _: message_id + "_bot"

        def message(key, text, user="ou_reader", **refs):
            message_id = "om_" + key
            self.assertTrue(enqueue_message(self.db, {"event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": user}},
                "message": dict(message_id=message_id, chat_id="oc_test", chat_type="group",
                                message_type="text", content=json.dumps({"text": "@bot " + text}),
                                mentions=[{"key": "@bot", "id": {"open_id": "ou_bot"}}], **refs),
            }}))
            self.assertTrue(process_message(self.db, client))
            return results[message_id]

        original = "现场物料采购每场最多报多少？"
        self.assertIn("projects", message("question", original)["clarification"])
        foreign = message("foreign", "青禾项目", "ou_other", parent_id="om_question_bot")
        separate = message("separate", "青禾项目", thread_id="omt_other")
        self.assertIsNone(foreign["continued_from"])
        self.assertIsNone(separate["continued_from"])
        resumed = message("selection", "青禾项目")
        self.assertEqual(resumed["continued_from"], "om_question")
        self.assertEqual(resumed["amount"], 300)
        self.assertIn(original, resumed["effective_question"])
        self.assertIsNone(message("later", "青禾项目")["continued_from"])

        with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "qinghe"}):
            original = "青禾现场物料采购每场最多报多少？"
            actual_ask = Harness.ask

            def ask(h, actor, workspace, question, *args, **kwargs):
                if question == original:
                    return {"result": {"status": "clarify", "space": workspace, "answer": "请补充场次类型。"},
                            "events": []}
                return actual_ask(h, actor, workspace, question, *args, **kwargs)

            with patch.object(Harness, "ask", autospec=True, side_effect=ask):
                self.assertEqual(message("details", original)["clarification"], {"workspace": "qinghe"})
                resumed = message("ordinary", "普通场", parent_id="om_details_bot")
                self.assertEqual(resumed["continued_from"], "om_details")
                self.assertEqual(resumed["amount"], 300)
                self.assertIn("普通场", resumed["effective_question"])

        self.assertIn("projects", message("revocation", "每场现场物料能报多少？")["clarification"])
        with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "qinghe"}):
            denied = message("revoked", "松果项目")
        self.assertIn("未授权", denied["answer"])
        self.assertEqual(denied["citations"], [])

    def test_group_folder_reconciles_new_removed_and_revoked_docs(self):
        from unittest.mock import Mock

        folder = "https://demo.feishu.cn/drive/folder/group_sources"
        url = "https://demo.feishu.cn/docx/songguo_new"
        body = "松果新材料的特别流程见此段。"
        item = {"type": "docx", "token": "songguo_new", "name": "松果新材料", "url": url}
        client = Mock()
        client.folder_files.return_value = [item]
        client.snapshot.return_value = (1, "松果新材料", EFFECTIVE, {"paragraph": body})
        with patch.dict("os.environ", {
            "FEISHU_GROUP_SOURCE_FOLDER": folder, "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:songguo_new",
            "FEISHU_GROUP_PROJECTS": "qinghe",
        }), patch("agent_harness.feishu_group_sources.FeishuClient", return_value=client):
            reply = group_answer(self.harness, "今天每场物料能报多少")
            self.assertIn("青禾还是松果", reply["answer"])
            reply = group_answer(self.harness, "查原文：松果新材料特别流程")
            self.assertEqual([c["body"] for c in reply["citations"]], [body])
            client.folder_files.side_effect = FeishuError("飞书 API HTTP 403", code=1061004)
            with self.assertLogs(level="ERROR"):
                reply = group_answer(self.harness, "查原文：松果新材料特别流程")
            self.assertIn("机器人无权读取群资料文件夹", reply["answer"])
            self.assertEqual((reply["citations"], reply["pending"]), ([], []))
            client.folder_files.side_effect = None
            client.snapshot.side_effect = FeishuError("无权限")
            reply = group_answer(self.harness, "查原文：松果新材料特别流程")
            self.assertIn("未绑定【松果】", reply["answer"])
            self.assertEqual(reply["citations"], [])
            client.snapshot.side_effect = None
            client.folder_files.return_value = []
            reply = group_answer(self.harness, "查原文：松果新材料特别流程")
            self.assertIn("未绑定【松果】", reply["answer"])
            self.assertEqual(reply["citations"], [])

    def test_configured_project_discovers_and_refreshes_without_promoting_revisions(self):
        from unittest.mock import Mock

        projects = Path(self.database).with_name("site-projects.json")
        projects.write_text(json.dumps({
            "spaces": {"orchid": {"name": "兰舟", "owner": "兰舟负责人"}},
            "actors": {
                "site_reader": {"member": ["team", "orchid"], "owner": []},
                "site_owner": {"member": ["orchid"], "owner": ["orchid"]},
            },
        }), encoding="utf-8")
        doc = "orchid_handbook"
        url = f"https://demo.feishu.cn/docx/{doc}"
        first = "兰舟正式驻场员工每日午餐补贴上限为 42 元。"
        second = first.replace("42", "48")
        client = Mock()
        client.folder_files.return_value = [
            {"token": doc, "name": "兰舟活动规范", "type": "docx", "url": url},
            {"token": "unassigned", "name": "无法归属的资料", "type": "docx"},
        ]

        def snapshot(token, since):
            if token != doc:
                return 1, "无法归属的资料", EFFECTIVE, {"lunch": "午餐金额 99 元。"}
            when = f"2026-11-{26 + client.revision}T00:00:00.000000+08:00"
            blocks = {"lunch": {1: first, 2: second, 3: second.replace("48", "65")}[client.revision]}
            return client.revision, "兰舟活动规范", when, blocks if since != client.revision else None

        client.snapshot.side_effect = snapshot
        with patch.dict("os.environ", {
            "AGENT_HARNESS_PROJECT_CONFIG": str(projects), "FEISHU_GROUP_ACTOR": "site_reader",
            "FEISHU_GROUP_SOURCE_FOLDER": "https://demo.feishu.cn/drive/folder/site",
        }), patch("agent_harness.feishu_group_sources.FeishuClient", return_value=client), \
             patch("agent_harness.feishu_group_sources.logging.warning"):
            h = Harness(self.db)
            client.revision = 1
            result = group_answer(h, "兰舟实习生午餐报多少？")
            self.assertTrue(result["reference_only"])
            self.assertIsNone(result["amount"])
            self.assertEqual(result["citations"][0]["body"], first)
            self.assertIsNone(self.db.execute("SELECT 1 FROM feishu_documents WHERE id='unassigned'").fetchone())
            client.revision = 2
            result = group_answer(h, "查原文：兰舟午餐")
            self.assertEqual(result["citations"][0]["body"], second)
            self.assertEqual(classify_baseline(h, "site_owner", doc, 2, "sop", "2099-01-01T00:00:00+08:00")["status"],
                             "classified")
            client.revision = 3
            result = group_answer(h, "兰舟午餐补贴上限多少？")
            self.assertIsNone(result.get("amount"))
            self.assertFalse(result["citations"])
            revisions = self.db.execute(
                """SELECT f.revision,s.revision FROM feishu_documents f
                   JOIN feishu_indexed_sources s ON s.document=f.id WHERE f.id=?""", (doc,)
            ).fetchone()
            self.assertEqual(tuple(revisions), (3, 2))
            client.snapshot.side_effect = FeishuError("读取超时", retryable=True)
            result = group_answer(h, "兰舟午餐补贴上限多少？")
            self.assertIn("暂时无法核对", result["answer"])
            self.assertFalse(result["citations"])

    def test_group_document_links_use_only_currently_readable_listed_documents(self):
        from unittest.mock import Mock

        songguo = "https://demo.feishu.cn/docx/songguo_new"
        qinghe = "https://demo.feishu.cn/docx/qinghe_new"
        body = "松果新材料的特别流程见此段。"
        saved_body = "青禾的材料领用需要登记。"
        with self.db:
            self.db.execute("INSERT INTO feishu_documents VALUES(?,?,?,?,?,?)",
                            ("qinghe_new", "qinghe", "青禾新材料", qinghe, 1, EFFECTIVE))
            self.db.execute("INSERT INTO feishu_blocks VALUES(?,?,?,?)",
                            ("qinghe_new", "saved", 0, saved_body))
        snapshots = {
            "songguo_new": (1, "松果新材料", EFFECTIVE, {"paragraph": body}),
            "qinghe_new": (2, "青禾新材料", EFFECTIVE, {"paragraph": "青禾领用流程有待核对的新修订。"}),
        }
        client = Mock()
        client.folder_files.side_effect = FeishuError("飞书 API HTTP 403", code=1061004)
        client.snapshot.side_effect = lambda token, since: snapshots[token]
        with patch.dict("os.environ", {
            "FEISHU_GROUP_SOURCE_FOLDER": "https://demo.feishu.cn/drive/folder/forbidden",
            "FEISHU_GROUP_SOURCE_DOCS": f"{songguo}?from=drive,{qinghe},{songguo}",
            "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:songguo_new",
        }), patch("agent_harness.feishu_group_sources.FeishuClient", return_value=client):
            reply = group_answer(self.harness, "查原文：松果新材料特别流程")
            citation, = reply["citations"]
            self.assertEqual((citation["url"], citation["body"]), (songguo, body))
            self.assertEqual(client.snapshot.call_count, 2)

            def snapshot(token, since):
                if token == "songguo_new":
                    raise FeishuError("无权限")
                return snapshots[token]

            client.snapshot.side_effect = snapshot
            with self.assertLogs(level="WARNING"):
                denied = group_answer(self.harness, "查原文：松果新材料特别流程")
                allowed = group_answer(self.harness, "查原文：青禾新材料领用")
            self.assertIn("未绑定【松果】", denied["answer"])
            self.assertEqual((denied["citations"], denied["pending"]), ([], []))
            citation, = allowed["citations"]
            self.assertEqual((citation["url"], citation["body"]),
                             (qinghe, snapshots["qinghe_new"][3]["paragraph"]))
            client.folder_files.assert_not_called()

    def test_group_uses_verified_songguo_revision_without_qinghe_clues(self):
        from unittest.mock import Mock

        client = DemoClient()
        body = "松果高温防暑冰饮已含在物料预算中，额外补贴为零。"
        client.blocks = {"sub": body}
        url = "https://demo.feishu.cn/docx/songguo_doc"
        bind(self.harness, "s_owner", "songguo", url, client)
        at = "2026-11-10T00:00:00+08:00"
        self.assertEqual(classify_baseline(self.harness, "q_owner", url, 1, "sop", at)["status"], "deny")
        with self.assertRaisesRegex(ValueError, "版本不一致"):
            classify_baseline(self.harness, "s_owner", url, 2, "sop", at)
        classify_baseline(self.harness, "s_owner", url, 1, "sop", at)
        ref = self.db.execute(
            "SELECT c.ref FROM chunks c JOIN feishu_indexed_sources s ON s.indexed_doc=c.doc WHERE s.document=?",
            ("songguo_doc",),
        ).fetchone()["ref"]
        model = Mock()
        model.generate.return_value = (
            dict(status="answer", topic_ref=ref, answer="松果有额外高温补贴。",
                 citations=[ref], quotes=[dict(ref=ref, quote=body)]),
            None,
        )
        self.harness.model = model
        with patch.dict("os.environ", {
            "FEISHU_GROUP_PROJECTS": "qinghe,songguo", "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:songguo_doc",
        }):
            reply = group_answer(self.harness, "松果周末户外场35度高温能报80元补贴吗")
        self.assertEqual(reply["answer"], body)
        self.assertEqual([c["url"] for c in reply["citations"]], [url])
        self.assertEqual(reply["tool_rounds"], 0)
        model.generate.assert_called_once()
        self.assertEqual([row["ref"] for row in model.generate.call_args.args[2]], [ref])
        model.next_turn.assert_not_called()

    def test_group_without_model_does_not_automatically_quote_source(self):
        with patch.dict("os.environ", {
            "FEISHU_GROUP_API_KEY": "", "DEEPSEEK_API_KEY": "",
            "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:qinghe_doc",
        }):
            reply = group_answer(self.harness, "150元顺丰加急谁审批")
        self.assertIn("模型未配置", reply["answer"])
        self.assertEqual(reply["citations"], [])

    def test_group_retrieves_team_after_irrelevant_project_clause(self):
        from tests.test_tool_agent import FakeModel, call

        for question, body, ref in [
            ("青禾实习生午餐能报多少", "实习生午餐每人每日上限 18 元。", "G02#intern"),
            ("150元顺丰加急谁审批", "顺丰加急快递超过 100 元由部门总监书面审批。", "G02#express"),
        ]:
            with self.subTest(question=question), patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Q01,G02"}):
                with self.db:
                    row = self.db.execute("INSERT INTO chunks(ref,doc,family,body) VALUES(?,'G02',?,?)",
                                          (ref, ref.split("#")[1], body))
                    self.db.execute("INSERT INTO search(rowid,tokens) VALUES(?,?)", (row.lastrowid, " ".join(tokens(body))))
                    self.db.execute("INSERT INTO rule_windows VALUES(?,'2026-11-01',NULL,NULL)", (ref,))
                is_lunch = "午餐" in body
                answer = dict(status="answer", topic_ref=ref, answer=body, citations=[ref],
                              amount=18 if is_lunch else None, unit="人/日" if is_lunch else None,
                              quotes=[dict(ref=ref, quote=body)])
                final_turns = [answer] if is_lunch else [dict(answer, answer="150 元须审批。"), answer]
                model = FakeModel(
                    [call("1", "search_docs", query=question), call("1b", "search_docs", query="雨天物料")],
                    [call("2", "supplement_search", query=question)],
                    [call("3", "read_clause_context", ref=ref)],
                    *final_turns,
                )
                model_steps = []
                next_turn = model.next_turn

                def record_turn(trace, messages, seen, tools_enabled):
                    output, calls, problem = next_turn(trace, messages, seen, tools_enabled)
                    model_steps.append(tools_enabled)
                    trace.log("model_output", tool_calls=calls)
                    return output, calls, problem

                model.next_turn = record_turn
                self.harness.model = model
                result = group_answer(self.harness, question)
                expected_tools = ["search_docs", "supplement_search", "read_clause_context"]
                self.assertEqual(model_steps, expected_tools + [False] * len(final_turns))
                self.assertEqual(result["tool_rounds"], 3)
                self.assertEqual([c["body"] for c in result["citations"]], [body])
                self.assertEqual(result["pending"], [])

    def test_feedback_verifier_rejects_a_quote_with_the_old_amount(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        client = Mock()
        completion = client.chat.completions.create.return_value
        row = {"space": "qinghe", "question": QUESTION, "correction": "改成 400 元/场",
               "evidence": "青禾补贴通知第 2 段"}
        with patch.dict("os.environ", {
            "DEEPSEEK_API_KEY": "mock-model", "FEISHU_GROUP_SHARED_DOCS": "docx:qinghe_doc",
        }), patch("agent_harness.feishu_feedback.ChatModel.connect",
                  side_effect=lambda: ChatModel(client, RuntimeError, "test-model")):
            completion.choices = [SimpleNamespace(message=SimpleNamespace(content=json.dumps(
                {"status": "supported", "quote": BEFORE}
            )))]
            self.assertEqual(verify_evidence(self.harness, row)["status"], "unverified")
            replacement = BEFORE.replace("300", "400")
            with self.db:
                self.db.execute("UPDATE feishu_blocks SET body=? WHERE block_id='kit'", (replacement,))
            completion.choices[0].message.content = json.dumps({"status": "supported", "quote": replacement})
            self.assertEqual(verify_evidence(self.harness, row), {"status": "supported", "text": replacement})

    def test_feedback_verifier_retries_timeout_and_stops_on_bad_request(self):
        from unittest.mock import Mock

        class ProviderError(Exception):
            def __init__(self, status):
                self.status_code = status

        row = {"space": "qinghe", "question": QUESTION, "correction": "上限是 300 元/场",
               "evidence": "青禾补贴通知第 2 段"}
        for status, attempts in ((408, 2), (400, 1)):
            client = Mock()
            completion = Mock()
            completion.choices = [Mock()]
            completion.choices[0].message.content = json.dumps({"status": "supported", "quote": BEFORE})
            client.chat.completions.create.side_effect = [ProviderError(status), completion]
            with (self.subTest(status=status), patch.dict("os.environ", {
                "DEEPSEEK_API_KEY": "mock-model", "FEISHU_GROUP_SHARED_DOCS": "docx:qinghe_doc",
            }), patch.object(ChatModel, "connect", return_value=ChatModel(client, ProviderError, "test-model")),
                  patch("agent_harness.model_client.sleep") as backoff):
                result = verify_evidence(self.harness, row)
                self.assertEqual(client.chat.completions.create.call_count, attempts)
                self.assertEqual(backoff.call_count, attempts - 1)
                if status == 408:
                    self.assertEqual(result, {"status": "supported", "text": BEFORE})
                else:
                    self.assertEqual(result, {"status": "unverified", "text": "模型请求失败，请核对原始依据。"})

    def test_group_feedback_review_replays_question_and_notifies_reporter(self):
        from unittest.mock import Mock

        h = self.harness
        with patch.dict("os.environ", {
            "FEISHU_GROUP_ID": "oc_test", "FEISHU_GROUP_SHARED_DOCS": "Q01", "DEEPSEEK_API_KEY": "",
        }):
            with self.db:
                self.db.execute(
                    """INSERT INTO feishu_bot_messages(message_id,chat_id,question,status,ready_at)
                       VALUES('om_feedback','oc_test',?,'sent',0)""", (QUESTION,),
                )
                self.db.execute("INSERT INTO feishu_answer_context VALUES('om_feedback','Q01#kit','Q01')")
            value = {"message_id": "om_feedback", "action": "open_rule_feedback"}
            form = feedback_action(self.db, "ou_reporter", value, {}, "oc_test")
            inputs = form["card"]["data"]["elements"][1]["elements"]
            self.assertEqual([element["name"] for element in inputs[:-1]], ["correction", "evidence"])
            value["action"] = "submit_rule_feedback"
            fields = {"correction": "现场物料上限改成 400 元/场", "evidence": "某次会议纪要"}
            self.assertEqual(feedback_action(self.db, "ou_reporter", value, fields, "oc_other")["toast"]["type"],
                             "error")
            for _ in range(2):
                self.assertEqual(feedback_action(self.db, "ou_reporter", value, fields, "oc_test")["toast"]["type"],
                                 "success")
            process_feedback(h)
            candidate, = self.db.execute("SELECT candidate FROM feishu_feedback").fetchone()
            with self.assertRaises(PermissionError), self.db:
                decide(h, "q_reader", candidate, 0, "approve")
            self.assertEqual(group_answer(h, QUESTION)["amount"], 300)
            with patch.object(h, "ask", return_value={"result": {"status": "clarify"}}):
                with self.assertRaisesRegex(ValueError, "原题复验未命中"), self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    decide(h, "q_owner", candidate, 0, "approve")
            self.assertEqual(group_answer(h, QUESTION)["amount"], 300)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                approved = decide(h, "q_owner", candidate, 0, "approve")
            self.assertEqual(approved["regression"]["question"], QUESTION)
            self.assertIn("400", approved["regression"]["answer"])
            self.assertEqual(group_answer(h, QUESTION)["amount"], 400)
            client = Mock()
            notify_decisions(h, client)
            notify_decisions(h, client)
            client.send_review_card.assert_called_once()
            self.assertEqual(client.send_review_card.call_args.args[0], "ou_reporter")
            fields["correction"] = "现场物料上限改成 499 元/场"
            self.assertEqual(feedback_action(self.db, "ou_reporter", value, fields, "oc_test")["toast"]["type"],
                             "success")
            process_feedback(h)
            rejected, = self.db.execute("SELECT candidate FROM feishu_feedback WHERE decision IS NULL").fetchone()
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.assertEqual(decide(h, "q_owner", rejected, 0, "reject")["status"], "rejected")
            notify_decisions(h, client)
            self.assertIn("400", json.dumps(client.send_review_card.call_args.args[1], ensure_ascii=False))
            self.assertEqual(group_answer(h, QUESTION)["amount"], 400)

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
            self.assertIn("360", cards.replies[-1]["elements"][1]["text"]["content"])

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

    def test_owner_feedback_card_push_backoff_and_card_decisions(self):
        from unittest.mock import Mock

        with patch.dict("os.environ", {
            "FEISHU_GROUP_ID": "oc_test",
            "FEISHU_GROUP_SHARED_DOCS": "Q01",
            "FEISHU_ACTOR_OPEN_IDS": '{"q_owner":"ou_lin","dual":"ou_zhou"}',
            "FEISHU_OPERATOR_NAMES": '{"ou_reporter":"王小二"}',
            "FEISHU_WORKBENCH_URL": "https://demo.example/workbench/",
            "DEEPSEEK_API_KEY": "",
        }):
            with self.db:
                for mid in ("om_fb_1", "om_fb_2"):
                    self.db.execute(
                        """INSERT INTO feishu_bot_messages(message_id,chat_id,question,status,ready_at)
                           VALUES(?,'oc_test',?,'sent',0)""",
                        (mid, QUESTION),
                    )
                    self.db.execute("INSERT INTO feishu_answer_context VALUES(?,'Q01#kit','Q01')", (mid,))
            for mid, corr in (("om_fb_1", "现场物料上限改成 400 元/场"), ("om_fb_2", "现场物料上限改成 499 元/场")):
                feedback_action(
                    self.db,
                    "ou_reporter",
                    {"message_id": mid, "action": "submit_rule_feedback"},
                    {"correction": corr, "evidence": "某次会议纪要"},
                    "oc_test",
                )
            process_feedback(self.harness)
            c1, c2 = [row[0] for row in self.db.execute("SELECT candidate FROM feishu_feedback ORDER BY id")]

            client = Mock()
            client.send_review_card.side_effect = FeishuError("temporary")
            delay = send_owner_feedback_cards(self.harness, client)
            self.assertIsNotNone(delay)
            self.assertEqual(client.send_review_card.call_count, 2)
            self.assertEqual(
                [tuple(row) for row in self.db.execute(
                    "SELECT owner_attempts, owner_notified_at FROM feishu_feedback ORDER BY id"
                )],
                [(1, None), (1, None)],
            )
            # Backoff prevents immediate resend until owner_notify_after elapses.
            client.send_review_card.reset_mock()
            send_owner_feedback_cards(self.harness, client)
            client.send_review_card.assert_not_called()

            with self.db:
                self.db.execute("UPDATE feishu_feedback SET owner_notify_after=0")
            client.send_review_card.side_effect = None
            self.assertIsNone(send_owner_feedback_cards(self.harness, client))
            self.assertEqual(client.send_review_card.call_count, 2)
            self.assertTrue(all(call.args[0] == "ou_lin" for call in client.send_review_card.call_args_list))
            card_one = client.send_review_card.call_args_list[0].args[1]
            self.assertEqual(card_one["header"]["template"], "orange")
            card_json = json.dumps(card_one, ensure_ascii=False)
            self.assertIn("王小二", card_json)
            self.assertIn("核准并自动复验", card_json)
            self.assertIn("去工作台编辑生效时间", card_json)
            # Idempotent: already notified cards are not resent.
            client.send_review_card.reset_mock()
            send_owner_feedback_cards(self.harness, client)
            client.send_review_card.assert_not_called()

            # Non-owner and stale revision are rejected.
            notify = Event()
            approve_val = {"action": "decide_feishu_feedback", "candidate": c1, "revision": 0, "decision": "approve"}
            self.assertEqual(_card_response(self.db, notify, "ou_zhou", approve_val, {}, None)["toast"]["type"], "error")
            self.assertFalse(notify.is_set())
            self.assertEqual(
                decide_from_card(self.db, "ou_lin", {**approve_val, "revision": 99})["toast"]["type"],
                "error",
            )

            # Owner approves candidate 1 via card action -> publishes, runs regression, refreshes card, sets notify.
            approved = _card_response(self.db, notify, "ou_lin", approve_val, {}, None)
            self.assertTrue(notify.is_set())
            self.assertEqual(approved["toast"]["type"], "success")
            self.assertEqual(approved["card"]["data"]["header"]["template"], "green")
            self.assertIn("原题自动复验通过", json.dumps(approved["card"], ensure_ascii=False))
            self.assertEqual(decide_from_card(self.db, "ou_lin", approve_val)["toast"]["type"], "info")

            # Owner rejects candidate 2 via card action -> grey card and preserves 400 rule.
            reject_val = {"action": "decide_feishu_feedback", "candidate": c2, "revision": 0, "decision": "reject"}
            rejected = _card_response(self.db, notify, "ou_lin", reject_val, {}, None)
            self.assertEqual(rejected["toast"]["type"], "success")
            self.assertEqual(rejected["card"]["data"]["header"]["template"], "grey")
            self.assertEqual(group_answer(self.harness, QUESTION)["amount"], 400)

            client.send_review_card.reset_mock()
            notify_decisions(self.harness, client)
            self.assertEqual(client.send_review_card.call_count, 2)
            self.assertTrue(all(call.args[0] == "ou_reporter" for call in client.send_review_card.call_args_list))

    def test_clarify_project_buttons_click_resume_and_access_check(self):
        from contextlib import nullcontext
        from io import BytesIO
        from unittest.mock import Mock
        try:
            from fastapi.testclient import TestClient
            from agent_harness import web_api
        except ImportError:
            self.skipTest("需要工作台的 FastAPI 与 HTTP 测试依赖")

        self.enterContext(patch.object(web_api, "DB_PATH", self.database))
        self.enterContext(patch.dict("os.environ", {
            "FEISHU_GROUP_ID": "oc_test",
            "FEISHU_BOT_OPEN_ID": "ou_bot",
            "FEISHU_GROUP_API_TOKEN": "bridge",
            "FEISHU_GROUP_SHARED_DOCS": "Q01",
            "FEISHU_GROUP_PROJECTS": "qinghe,songguo",
        }))
        api = self.enterContext(TestClient(web_api.app))
        results = {}

        def backend(request, timeout):
            resp = api.post("/api/ask", content=request.data, headers=dict(request.header_items()))
            self.assertEqual(resp.status_code, 200)
            results[json.loads(request.data)["feishu_message_id"]] = resp.json()["result"]
            return nullcontext(BytesIO(resp.content))

        self.enterContext(patch("agent_harness.feishu_bot.urlopen", side_effect=backend))
        client = Mock()
        client.reply_card.side_effect = lambda mid, _card, _uuid=None: mid + "_bot"

        self.assertTrue(enqueue_message(self.db, {"event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_reader"}},
            "message": {
                "message_id": "om_clarify_btn", "chat_id": "oc_test", "chat_type": "group",
                "message_type": "text", "content": json.dumps({"text": "@bot 现场物料采购每场最多报多少？"}),
                "mentions": [{"key": "@bot", "id": {"open_id": "ou_bot"}}],
            },
        }}))
        self.assertTrue(process_message(self.db, client))
        clarify_card = client.reply_card.call_args.args[1]
        self.assertEqual(clarify_card["header"]["template"], "blue")
        actions = clarify_card["elements"][-1]["actions"]
        self.assertEqual([a["text"]["content"] for a in actions], ["查青禾项目", "查松果项目"])
        qinghe_btn = actions[0]["value"]

        # Another user or another chat cannot trigger clarification selection.
        self.assertEqual(select_clarify_project(self.db, "ou_other", qinghe_btn, "oc_test")["toast"]["type"], "error")
        self.assertEqual(select_clarify_project(self.db, "ou_reader", qinghe_btn, "oc_other")["toast"]["type"], "error")

        # Original asker clicks "查青禾项目" -> queued immediately and card updated in place.
        notify = Event()
        clicked = _card_response(self.db, notify, "ou_reader", qinghe_btn, {}, "oc_test")
        self.assertTrue(notify.is_set())
        self.assertEqual(clicked["toast"]["type"], "success")
        self.assertIn("青禾", json.dumps(clicked["card"], ensure_ascii=False))
        # Double-click while queued returns info toast without inserting duplicate.
        self.assertEqual(select_clarify_project(self.db, "ou_reader", qinghe_btn, "oc_test")["toast"]["type"], "info")

        client.reply_card.reset_mock()
        self.assertTrue(process_message(self.db, client))
        # Synthetic message replies to original om_clarify_btn with unique cb_ uuid.
        target_mid, answer_card, reply_uuid = client.reply_card.call_args.args
        self.assertEqual(target_mid, "om_clarify_btn")
        self.assertTrue(reply_uuid.startswith("cb_"))
        self.assertIn("**300 元/场**", answer_card["elements"][1]["text"]["content"])
        self.assertEqual(results[reply_uuid]["continued_from"], "om_clarify_btn")
        # Already consumed clarification returns info toast on late button click.
        self.assertEqual(select_clarify_project(self.db, "ou_reader", qinghe_btn, "oc_test")["toast"]["type"], "info")

        # If project access is revoked before worker runs, answer denies cleanly without leaking.
        self.assertTrue(enqueue_message(self.db, {"event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_reader"}},
            "message": {
                "message_id": "om_revoked_btn", "chat_id": "oc_test", "chat_type": "group",
                "message_type": "text", "content": json.dumps({"text": "@bot 物料采购每场报多少？"}),
                "mentions": [{"key": "@bot", "id": {"open_id": "ou_bot"}}],
            },
        }}))
        self.assertTrue(process_message(self.db, client))
        revoked_btn = client.reply_card.call_args.args[1]["elements"][-1]["actions"][0]["value"]
        self.assertEqual(select_clarify_project(self.db, "ou_reader", revoked_btn, "oc_test")["toast"]["type"], "success")
        with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "songguo"}):
            self.assertTrue(process_message(self.db, client))
        last_uuid = client.reply_card.call_args.args[2]
        self.assertIn("未授权", results[last_uuid]["answer"])
        self.assertEqual(results[last_uuid]["citations"], [])

    def test_help_card_empty_mention_and_reactions(self):
        from unittest.mock import Mock

        self.assertTrue(is_help_command(""))
        self.assertTrue(is_help_command("怎么用？"))
        self.assertFalse(is_help_command("青禾物料上限怎么算？"))
        self.assertFalse(is_capture_command("上次例会总结了什么规则？"))

        with patch.dict("os.environ", {"FEISHU_GROUP_ID": "oc_test", "FEISHU_BOT_OPEN_ID": "ou_bot"}):
            empty_mention = {"event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_reader"}},
                "message": {
                    "message_id": "om_empty", "chat_id": "oc_test", "chat_type": "group",
                    "message_type": "text", "content": json.dumps({"text": "@_bot   "}),
                    "mentions": [{"key": "@_bot", "id": {"open_id": "ou_bot"}}],
                },
            }}
            self.assertTrue(enqueue_message(self.db, empty_mention))
            client = Mock()
            client.add_reaction.return_value = "rx_eyes_1"
            client.reply_card.return_value = "om_help_reply"
            with patch("agent_harness.feishu_bot._ask_backend") as ask:
                self.assertTrue(process_message(self.db, client))
            ask.assert_not_called()
            client.add_reaction.assert_any_call("om_empty", "OnIt")
            client.delete_reaction.assert_called_once_with("om_empty", "rx_eyes_1")
            client.add_reaction.assert_any_call("om_empty", "DONE")
            card = client.reply_card.call_args.args[1]
            self.assertEqual(card["header"]["template"], "blue")
            self.assertIn("使用指南", card["header"]["title"]["content"])

            # Reaction failure must not block answering.
            client.reset_mock()
            client.add_reaction.side_effect = FeishuError("reaction denied")
            help_msg = {"event": {
                "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_reader"}},
                "message": {
                    "message_id": "om_help_2", "chat_id": "oc_test", "chat_type": "group",
                    "message_type": "text", "content": json.dumps({"text": "@_bot 帮助！"}),
                    "mentions": [{"key": "@_bot", "id": {"open_id": "ou_bot"}}],
                },
            }}
            self.assertTrue(enqueue_message(self.db, help_msg))
            with patch("agent_harness.feishu_bot._ask_backend") as ask:
                self.assertTrue(process_message(self.db, client))
            ask.assert_not_called()
            client.reply_card.assert_called_once()
            client.delete_reaction.assert_not_called()

    @staticmethod
    def _conflict_model():
        from unittest.mock import Mock

        conflict_payload = dict(
            status="conflict",
            topic_ref="Y01#print",
            answer="发现同级冲突：Y01#print 为 35 元/单，Y05#print 为 55 元/单。",
            citations=["Y01#print", "Y05#print"],
            conflict_refs=["Y01#print", "Y05#print"],
        )
        conflict_model = Mock()
        conflict_model.structured_claims = True
        conflict_model.generate.return_value = (conflict_payload, None)
        conflict_model.next_turn.return_value = (conflict_payload, [], None)
        return conflict_model

    def test_group_answer_transaction_owns_only_validated_conflict_writes(self):
        question = "云帆城区自提印刷加急取件按多少报？"
        for options in ({"autocommit": True}, {"isolation_level": None}, {}):
            for nested in (False, True):
                with (self.subTest(options=options, nested=nested),
                      closing(sqlite3.connect(":memory:", **options)) as db,
                      patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "yunfan",
                                                "FEISHU_GROUP_SHARED_DOCS": "Y01,Y05"})):
                    h = Harness(db, model=self._conflict_model())
                    execute(db, h, "ingest")
                    if nested:
                        db.execute("BEGIN")
                        db.execute("INSERT INTO readers VALUES ('Y01','caller')")
                    with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "qinghe",
                                                   "FEISHU_GROUP_SHARED_DOCS": "Q01"}):
                        h.model = GroupModel()
                        ordinary = group_answer(h, "青禾普通场次的现场物料每场上限多少？")
                        self.assertEqual(ordinary["amount"], 300)
                        self.assertIsNone(db.execute("SELECT 1 FROM runs WHERE operation='ask'").fetchone())
                        self.assertEqual(db.in_transaction, nested)

                    h.model = self._conflict_model()
                    db.execute("""CREATE TEMP TRIGGER fail_ask BEFORE INSERT ON runs
                                  WHEN NEW.operation='ask' AND (SELECT count(*) FROM ticket_evidence)=2
                                  BEGIN SELECT RAISE(ABORT, 'failed conflict audit'); END""")
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "failed conflict audit"):
                        group_answer(h, question)
                    for table in ("tickets", "ticket_evidence"):
                        self.assertIsNone(db.execute(f"SELECT 1 FROM {table}").fetchone())
                    self.assertIsNone(db.execute("SELECT 1 FROM runs WHERE operation='ask'").fetchone())
                    self.assertEqual(db.in_transaction, nested)
                    db.execute("DROP TRIGGER fail_ask")
                    conflict = group_answer(h, question)
                    self.assertEqual(db.execute("SELECT id FROM tickets").fetchone()[0], conflict["ticket"])
                    self.assertEqual(db.execute("SELECT count(*) FROM ticket_evidence").fetchone()[0], 2)
                    self.assertEqual(db.execute("SELECT id FROM runs WHERE operation='ask'").fetchone()[0],
                                     conflict["clarification"]["conflict_run"])
                    self.assertEqual(db.in_transaction, nested)
                    if nested:
                        self.assertIsNotNone(db.execute("SELECT 1 FROM readers WHERE actor='caller'").fetchone())
                        db.execute("ROLLBACK")
                        self.assertIsNone(db.execute("SELECT 1 FROM tickets").fetchone())
                        self.assertIsNone(db.execute("SELECT 1 FROM runs WHERE operation='ask'").fetchone())

    def test_group_discovery_preserves_caller_writes_and_commits_owned_conflict(self):
        question = "云帆城区自提印刷加急取件按多少报？"
        source = "yunfan_notes"
        with (patch.dict("os.environ", {"FEISHU_GROUP_SHARED_DOCS": "Y01,Y05", "FEISHU_GROUP_SOURCE_DOCS": "",
                                        "FEISHU_GROUP_SOURCE_FOLDER": "https://demo.feishu.cn/drive/folder/team"}),
              patch("agent_harness.feishu_group_sources.FeishuClient") as make_client):
            client = make_client.return_value
            client.folder_files.return_value = [{"type": "docx", "token": source, "name": "云帆排班"}]
            client.snapshot.return_value = (1, "云帆排班", EFFECTIVE, {"shift": "值班表按月更新。"})
            self.harness.model = self._conflict_model()
            self.db.execute("INSERT INTO readers VALUES ('Y01','caller')")
            self.db.execute("""CREATE TEMP TRIGGER fail_index BEFORE INSERT ON feishu_source_versions
                               BEGIN SELECT RAISE(ABORT, 'failed index'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "failed index"):
                group_answer(self.harness, question)
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM readers WHERE actor='caller'").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM feishu_documents WHERE id=?", (source,)).fetchone())
            self.db.execute("DROP TRIGGER fail_index")
            self.assertTrue(group_answer(self.harness, question)["ticket"])
            self.db.rollback()
            self.assertIsNone(self.db.execute("SELECT 1 FROM tickets").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM feishu_documents WHERE id=?", (source,)).fetchone())

            with closing(sqlite3.connect(self.database, autocommit=True)) as db:
                result = group_answer(Harness(db, model=self._conflict_model()), question)
                self.assertFalse(db.in_transaction)

        with closing(sqlite3.connect(self.database)) as reader:
            self.assertEqual(reader.execute("SELECT revision FROM feishu_indexed_sources WHERE document=?",
                                            (source,)).fetchone(), (1,))
            ticket = result["ticket"]
            self.assertEqual(reader.execute("SELECT status FROM tickets WHERE id=?", (ticket,)).fetchone(), ("open",))
            self.assertEqual(set(reader.execute("SELECT ref FROM ticket_evidence WHERE ticket=?", (ticket,))),
                             {("Y01#print",), ("Y05#print",)})
            audit = reader.execute("SELECT data FROM runs WHERE operation='ask' AND id=?",
                                   (result["clarification"]["conflict_run"],)).fetchone()
            self.assertEqual(json.loads(audit[0])["result"]["ticket"], ticket)

    def test_conflict_card_layout_and_citation_excerpt_truncation(self):
        self.harness.model = self._conflict_model()
        with patch.dict("os.environ", {"FEISHU_GROUP_PROJECTS": "yunfan", "FEISHU_GROUP_SHARED_DOCS": "Y01,Y05"}):
            result = group_answer(self.harness, "云帆城区自提印刷加急取件按多少报？")
        self.assertTrue(result["ticket"])
        self.assertEqual(result["owner"], "周予")
        self.assertEqual(len(result["conflict_clauses"]), 2)
        card = _card(result, "om_conflict")
        self.assertEqual(card["header"]["template"], "red")
        self.assertIn("规则冲突待确认", card["header"]["title"]["content"])
        self.assertIn(f"#{result['ticket']}", card["elements"][0]["text"]["content"])
        self.assertIn("周予", card["elements"][0]["text"]["content"])
        serialized = json.dumps(card, ensure_ascii=False)
        self.assertIn("冲突条款", serialized)
        self.assertNotIn("Y01#print", serialized)
        self.assertNotIn("Y05#print", serialized)

        # Long citation body is truncated on regular answers, while reference_only keeps longer excerpts.
        long_body = "现场物料报销细则说明：" + ("甲" * 260)
        base = dict(
            answer="上限为 300 元/场。",
            amount=300,
            unit="场",
            as_of="2026-11-22T10:00:00+08:00",
            project="青禾",
            workspace="qinghe",
            citations=[dict(
                title="长规则文档",
                url=None,
                body=long_body,
                starts="2026-11-01T00:00:00+08:00",
                ends=None,
                paragraph=1,
                source_label="正式规则",
                source_weight=4,
            )],
            pending=[],
        )
        regular_card = _card(base)
        self.assertIn("…", regular_card["elements"][2]["text"]["content"])
        self.assertLess(len(regular_card["elements"][2]["text"]["content"]), 240)
        ref_card = _card({**base, "reference_only": True, "amount": None, "unit": None})
        self.assertIn("甲" * 240, ref_card["elements"][2]["text"]["content"])

    def test_rule_card_ignore_clears_group_warning_and_blocks_non_owner(self):
        from unittest.mock import Mock

        self.client.edit()
        self.assertTrue(enqueue(self.db, event("edit-ignore")))
        self.assertTrue(self.drain())
        stage_changes(self.harness)
        cards = Mock()
        with patch.dict("os.environ", {
            "FEISHU_ACTOR_OPEN_IDS": '{"q_owner":"ou_lin","dual":"ou_zhou"}',
            "FEISHU_GROUP_SHARED_DOCS": "Q01,docx:qinghe_doc",
            "FEISHU_WORKBENCH_URL": "https://demo.example/workbench/",
        }):
            send_due_cards(self.harness, cards)
            kit_card = next(
                call.args[1]
                for call in cards.send_review_card.call_args_list
                if "360" in call.args[1]["elements"][0]["text"]["content"]
            )
            actions = kit_card["elements"][-1]["actions"]
            self.assertEqual(actions[0]["value"]["action"], "approve_feishu_rule")
            self.assertEqual(actions[1]["value"]["action"], "reject_feishu_rule")
            self.assertEqual(actions[2]["text"]["content"], "去工作台设定生效时间")
            ignore_val = actions[1]["value"]

            # Non-owner cannot ignore the change.
            self.assertEqual(reject_from_card(self.db, "ou_zhou", ignore_val)["toast"]["type"], "error")
            self.assertTrue(group_answer(self.harness, QUESTION)["pending"])

            # Owner ignores the change -> grey card, rejected candidate, no more group warning.
            notify = Event()
            res = _card_response(self.db, notify, "ou_lin", ignore_val, {}, None)
            self.assertEqual(res["toast"]["type"], "success")
            self.assertEqual(res["card"]["data"]["header"]["template"], "grey")
            self.assertIn("已忽略", res["card"]["data"]["header"]["title"]["content"])
            self.assertEqual(
                self.db.execute("SELECT state FROM raw_candidates WHERE id=?", (ignore_val["candidate"],)).fetchone()[0],
                "rejected",
            )
            self.assertEqual(reject_from_card(self.db, "ou_lin", ignore_val)["toast"]["type"], "info")
            after = group_answer(self.harness, QUESTION)
            self.assertEqual(after["pending"], [])
            self.assertNotIn("待负责人核准", json.dumps(_card(after), ensure_ascii=False))

            # Published rule cannot be ignored afterwards.
            other_card = next(
                call.args[1]
                for call in cards.send_review_card.call_args_list
                if "新增段落" in call.args[1]["elements"][0]["text"]["content"]
            )
            pub_approve = other_card["elements"][-1]["actions"][0]["value"]
            pub_ignore = other_card["elements"][-1]["actions"][1]["value"]
            self.assertEqual(approve_from_card(self.db, "ou_lin", pub_approve)["toast"]["type"], "success")
            self.assertEqual(reject_from_card(self.db, "ou_lin", pub_ignore)["toast"]["type"], "error")


class FeishuClientTests(unittest.TestCase):
    def test_feishu_read_retries_transport_failure_without_retrying_mutations(self):
        client = FeishuClient(None, None)
        with patch("agent_harness.feishu.urlopen",
                   side_effect=[URLError("timeout"), BytesIO(b'{"code":0}')]) as opened, \
             patch("agent_harness.feishu.sleep"):
            self.assertEqual(client._request("/drive/v1/files")["code"], 0)
            self.assertEqual(opened.call_count, 2)
        with patch("agent_harness.feishu.urlopen", side_effect=URLError("timeout")) as opened:
            with self.assertRaises(FeishuError):
                client._request("/im/v1/messages", method="POST")
            self.assertEqual(opened.call_count, 1)

    def test_http_errors_preserve_feishu_code_when_present(self):
        client = FeishuClient(None, None)
        for body, expected in ((b'{"code":1061004,"msg":"forbidden."}', 1061004), (b"Forbidden", None)):
            with self.subTest(body=body):
                response = HTTPError("https://open.feishu.cn", 403, "Forbidden", {}, BytesIO(body))
                with patch("agent_harness.feishu.urlopen", side_effect=response):
                    with self.assertRaisesRegex(FeishuError, "飞书 API HTTP 403") as error:
                        client._request("/drive/v1/files")
                self.assertEqual(error.exception.code, expected)
                if expected is not None:
                    self.assertIn(str(expected), str(error.exception))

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

    def test_reply_card_custom_uuid_and_reactions(self):
        client = FeishuClient("app_id", "app_secret")
        requests = []

        def fake_request(path, *, query=None, method="GET", body=None, token=None):
            requests.append((method, path, body, token))
            if path.endswith("/reactions"):
                return {"code": 0, "data": {"reaction_id": "rx_demo"}}
            return {"code": 0, "data": {"message_id": "om_reply"}}

        with patch.object(client, "_token", return_value="bot-token"), \
             patch.object(client, "_request", side_effect=fake_request):
            self.assertEqual(client.reply_card("om_1", {"header": {}}), "om_reply")
            self.assertEqual(client.reply_card("om_1", {"header": {}}, uuid="cb_123"), "om_reply")
            self.assertEqual(client.add_reaction("om_1", "OnIt"), "rx_demo")
            client.delete_reaction("om_1", "rx_demo")

        self.assertEqual(requests[0][2]["uuid"], "om_1")
        self.assertEqual(requests[1][2]["uuid"], "cb_123")
        self.assertEqual((requests[2][0], requests[2][1], requests[2][2]),
                         ("POST", "/im/v1/messages/om_1/reactions", {"reaction_type": {"emoji_type": "OnIt"}}))
        self.assertEqual((requests[3][0], requests[3][1]), ("DELETE", "/im/v1/messages/om_1/reactions/rx_demo"))


if __name__ == "__main__":
    unittest.main()
