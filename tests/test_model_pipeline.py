from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent_harness import model_client, web_api
from agent_harness.grounded_model import GroundedChatModel
from agent_harness.harness import Trace
from agent_harness.model_client import ChatModel
from agent_harness.raw_ingest import ExtractionModel
from agent_harness.tool_agent import ToolCallingChatModel


class StatusError(Exception):
    def __init__(self, status):
        self.status_code = status


def response():
    msg = SimpleNamespace(content='{"status":"need_evidence","answer":"缺少依据","citations":[]}', tool_calls=[])
    return SimpleNamespace(id="test", model="test-model", usage=None,
                           choices=[SimpleNamespace(message=msg, finish_reason="stop")])


class ClientTests(unittest.TestCase):
    def test_pool_reuses_connections_across_adapters_and_concurrent_leases(self):
        with (patch.object(model_client, "_POOL", OrderedDict()), patch.object(model_client, "_MAX_CLIENTS", 2),
              patch("openai.OpenAI", side_effect=lambda **kwargs: Mock()) as make,
              patch.dict("os.environ", {"DEEPSEEK_MODEL": "first"})):
            with closing(ChatModel.connect("test-a")) as active:
                shared = active.client

                def acquire(_):
                    with closing(ToolCallingChatModel.connect("test-a")) as adapter:
                        return adapter.client

                with ThreadPoolExecutor(max_workers=8) as pool:
                    self.assertEqual(set(pool.map(acquire, range(24))), {shared})
                self.assertEqual(make.call_count, 1)
                shared.close.assert_not_called()
                other = ChatModel.connect("test-b")
                self.assertIsNot(other.client, shared)
                evicted = other.client
                other.close()
                other.close()
                with patch.dict("os.environ", {"DEEPSEEK_MODEL": "second"}), closing(ChatModel.connect("test-a")) as m:
                    self.assertIsNot(m.client, shared)
                evicted.close.assert_called_once()
                with patch.object(model_client, "BASE_URL", "https://example.invalid"), closing(ChatModel.connect("test-a")) as m:
                    self.assertIsNot(m.client, shared)
                shared.close.assert_not_called()
            with closing(GroundedChatModel.connect("test-a")) as reopened:
                self.assertIs(reopened.client, shared)
            model_client._close_pool()
            shared.close.assert_called_once()

    def test_warm_leases_during_unrelated_client_setup_and_eviction(self):
        initializing, finish_init = Event(), Event()
        evicting, finish_close = Event(), Event()

        def pause_close():
            evicting.set()
            self.assertTrue(finish_close.wait(5))

        def create(**config):
            client = Mock()
            if config["api_key"] == "cold":
                initializing.set()
                self.assertTrue(finish_init.wait(5))
                client.close.side_effect = pause_close
            return client

        def lease(key):
            with closing(ChatModel.connect(key)) as adapter:
                return adapter.client

        with (patch.object(model_client, "_POOL", OrderedDict()), patch.object(model_client, "_MAX_CLIENTS", 1),
              patch("openai.OpenAI", side_effect=create) as make, closing(ChatModel.connect("warm")) as warm,
              ThreadPoolExecutor(max_workers=2) as pool):
            cold = pool.submit(lease, "cold")
            try:
                self.assertTrue(initializing.wait(2))
                self.assertIs(pool.submit(lease, "warm").result(timeout=2), warm.client)
                finish_init.set()
                self.assertTrue(evicting.wait(2))
                self.assertIs(pool.submit(lease, "warm").result(timeout=2), warm.client)
            finally:
                finish_init.set()
                finish_close.set()
            cold.result(timeout=2).close.assert_called_once()
            self.assertEqual(make.call_count, 2)

    def test_all_adapters_retry_only_transient_errors_and_bound_attempts(self):
        for cls in (ChatModel, GroundedChatModel, ToolCallingChatModel):
            for error, attempts, success in [
                (ConnectionError(), 2, True), (TimeoutError(), 2, True),
                (StatusError(408), 2, True), (StatusError(429), 2, True), (StatusError(503), 3, False),
                (StatusError(401), 1, False), (StatusError(400), 1, False),
                (StatusError(403), 1, False), (StatusError(404), 1, False),
            ]:
                with self.subTest(adapter=cls.__name__, error=error, status=getattr(error, "status_code", None)):
                    client = Mock()
                    client.chat.completions.create.side_effect = [error, response()] if success else [error] * attempts
                    adapter = cls(client, StatusError, "test-model")
                    trace = Trace("test", "ask", {})
                    with patch.object(model_client, "sleep") as backoff:
                        if cls is ToolCallingChatModel:
                            output, _, problem = adapter.next_turn(trace, [], [], True)
                        else:
                            output, problem = adapter.generate(trace, {}, [])
                    self.assertEqual(client.chat.completions.create.call_count, attempts)
                    self.assertEqual(trace.data["model_calls"], attempts)
                    self.assertEqual(backoff.call_count, attempts - 1)
                    self.assertEqual(output is not None, success)
                    self.assertEqual(problem, None if success else "provider_error")
                    retries = [event for event in trace.data["events"] if event["step"] == "model_retry"]
                    self.assertEqual([event["retry"] for event in retries], list(range(1, attempts)))

    def test_extraction_retries_transient_failure_and_preserves_terminal_error(self):
        for status, attempts in ((503, 2), (403, 1)):
            with self.subTest(status=status), patch.object(model_client, "sleep") as backoff:
                client = Mock()
                completion = response()
                completion.choices[0].message.content = '{"kind":"unknown","claims":[]}'
                client.chat.completions.create.side_effect = [StatusError(status), completion]
                extracted, info = ExtractionModel(client, StatusError, "test-model").extract("原文", {})
                self.assertEqual(client.chat.completions.create.call_count, attempts)
                self.assertEqual(backoff.call_count, attempts - 1)
                if status == 503:
                    self.assertEqual(extracted, {"kind": "unknown", "claims": []})
                    self.assertEqual(info["model"], "test-model")
                else:
                    self.assertIsNone(extracted)
                    self.assertEqual(info, {"model": "test-model", "error": "StatusError"})


class CompareTests(unittest.TestCase):
    def test_compare_modes_overlap_return_in_order_and_isolate_errors(self):
        # Two scoped modes used to hold SQLite's write lock across model calls.
        rendezvous = Barrier(2)
        model = Mock(structured_claims=False)

        def answer(trace, context, evidence, correction=None):
            rendezvous.wait(timeout=5)
            return {"status": "need_evidence", "answer": "缺少依据", "citations": [],
                    "topic_ref": evidence[0]["ref"]}, None

        model.generate.side_effect = answer
        with (TemporaryDirectory() as tmp, patch.object(web_api, "DB_PATH", Path(tmp) / "compare.db"),
              patch.object(GroundedChatModel, "connect", return_value=model),
              patch.object(web_api, "_get_embedder", return_value=SimpleNamespace(name="test", scores=lambda q, docs: [0.] * len(docs)))):
            req = web_api.CompareRequest(question="青禾场地可退押金找谁批？",
                                         modes=["hybrid", "unknown", "scoped_bm25", "hybrid"])
            rows = web_api.post_eval_compare(req, "test-key")["comparisons"]
            self.assertEqual([row["mode"] for row in rows], ["hybrid", "unknown", "scoped_bm25"])
            self.assertIn("error", rows[1])
            self.assertEqual([rows[i]["result"]["status"] for i in (0, 2)], ["need_evidence"] * 2)
            with closing(sqlite3.connect(web_api.DB_PATH)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM runs WHERE operation='ask'").fetchone()[0], 2)
