"""Exercise the BGE tokenizer/session boundary without downloading model weights."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    import numpy as np
except ImportError:
    np = None

from agent_harness.embeddings import BgeEmbedder
from agent_harness import hybrid
from agent_harness.harness import Harness, Trace, execute, instant


class Tokenizer:
    def __init__(self):
        self.batches = []

    def encode_batch(self, texts):
        self.batches.append(texts)
        ids = [[ord(char) % 53 + 1 for char in text[:512]] for text in texts]
        width = max(map(len, ids))
        return [SimpleNamespace(ids=row + [0] * (width - len(row)),
                                type_ids=[0] * width,
                                attention_mask=[1] * len(row) + [0] * (width - len(row)))
                for row in ids]


class Session:
    def get_inputs(self):
        return [SimpleNamespace(name=name) for name in ("input_ids", "attention_mask")]

    def run(self, outputs, inputs):
        ids = inputs["input_ids"] * inputs["attention_mask"]
        cls = np.stack((ids.sum(1), (ids % 7).sum(1), inputs["attention_mask"].sum(1)), axis=1)
        return [cls.astype(np.float32)[:, None, :]]


def embedder():
    tokenizer = Tokenizer()
    tokenizer_type = Mock()
    tokenizer_type.from_file.return_value.encode_batch.side_effect = tokenizer.encode_batch
    modules = {
        "onnxruntime": SimpleNamespace(SessionOptions=Mock, InferenceSession=Mock(return_value=Session())),
        "huggingface_hub": SimpleNamespace(hf_hub_download=Mock(return_value="local-model")),
        "tokenizers": SimpleNamespace(Tokenizer=tokenizer_type),
    }
    with patch.dict(sys.modules, modules):
        model = BgeEmbedder()
    return model, tokenizer.batches


@unittest.skipIf(np is None, "NumPy is an optional hybrid retrieval dependency")
class EmbeddingTests(unittest.TestCase):
    def test_bucketed_cosines_order_duplicates_and_partial_overlap(self):
        model, batches = embedder()
        query = "物料"
        bodies = ["甲" * 700, "审批", "登记", "A文", "登记", "乙" * 100, "卡片"]
        model.batch_size = 2
        expected = model._encode(bodies) @ model._encode(["为这个句子生成表示以用于检索相关文章：" + query])[0]
        batches.clear()
        actual = model.scores(query, iter(bodies))
        np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-5)
        self.assertCountEqual([text for batch in batches[:-1] for text in batch], set(bodies))
        self.assertTrue(all(len(batch) <= 2 for batch in batches[:-1]))
        self.assertIn([bodies[0]], batches)
        batches.clear()
        model.scores("不同问题", [bodies[-1], "新文", bodies[0]])
        self.assertEqual(batches[:-1], [["新文"]])
        self.assertEqual(model.scores(query, []), [])

    def test_bounded_memory_and_file_cache_across_instances_and_models(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.db"
            with closing(sqlite3.connect(path)) as db:
                Harness(db)
                model, batches = embedder()
                model.cache_size = 1
                expected = model.scores("查询", ["甲文", "乙文"], db=db)
                self.assertEqual(len(model._cache), 1)
                batches.clear()
                model.scores("查询", ["甲文"])
                self.assertEqual(batches[:-1], [["甲文"]])
                blobs = [row[0] for row in db.execute("SELECT vector FROM chunk_embeddings")]
                self.assertEqual(len(blobs), 2)
                for vector in blobs:
                    self.assertAlmostEqual(np.linalg.norm(np.frombuffer(vector, dtype="<f4")), 1.0, delta=1e-6)
            with closing(sqlite3.connect(path)) as db:
                fresh, batches = embedder()
                self.assertEqual(fresh.scores("查询", ["甲文", "乙文"], db=db), expected)
                self.assertEqual(len(batches), 1)
                fresh.name += "-different-model"
                batches.clear()
                fresh.scores("查询", ["甲文"], db=db)
                self.assertEqual(batches[:-1], [["甲文"]])

    def test_hybrid_persists_only_authorized_active_rows_across_actors(self):
        model, batches = embedder()
        with closing(sqlite3.connect(":memory:")) as db:
            h = Harness(db, embedder=model)
            execute(db, h, "ingest")
            snap = h._release()
            cached = set()
            for actor in ("q_owner", "q_reader", "y_reader"):
                batches.clear()
                rows, scope, params = hybrid._pool(
                    h, actor, snap, "qinghe", instant("2026-11-22T10:00:00+08:00")
                )
                visible = {row["ref"] for row in rows}
                self.assertEqual("Q07#audit" in visible, actor == "q_owner")
                expected = {h.doc_title(r["doc"]) + "\n" + r["body"] for r in rows}
                hybrid._retrieve(h, Trace(actor, "ask", {}), model, "审批", rows, scope, params, True)
                self.assertEqual({body for batch in batches[:-1] for body in batch}, expected - cached)
                cached.update(expected)
                self.assertEqual(db.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0], len(cached))

    def test_warm_request_finishes_during_unrelated_cold_inference(self):
        model, batches = embedder()
        expected = model.scores("查询", ["热条款"])
        started, resume = Event(), Event()
        encode = model._encode

        def pause_cold(texts):
            if texts == ["冷条款"]:
                started.set()
                self.assertTrue(resume.wait(5))
            return encode(texts)

        with patch.object(model, "_encode", side_effect=pause_cold), ThreadPoolExecutor(max_workers=3) as pool:
            cold = pool.submit(model.scores, "查询", ["冷条款"])
            try:
                self.assertTrue(started.wait(2))
                overlap = pool.submit(model.scores, "查询", ["冷条款"])
                warm = pool.submit(model.scores, "查询", ["热条款"])
                self.assertEqual(warm.result(timeout=2), expected)
            finally:
                resume.set()
            self.assertEqual(overlap.result(timeout=2), cold.result(timeout=2))
        self.assertEqual(batches.count(["冷条款"]), 1)

    def test_failed_outermost_cache_release_rolls_back_and_unlocks(self):
        model, _ = embedder()
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.db"
            with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path, timeout=0)) as writer:
                Harness(db)
                db.executescript("""
                    CREATE TABLE bad_ref(doc TEXT REFERENCES docs(id) DEFERRABLE INITIALLY DEFERRED);
                    CREATE TRIGGER fail_cache AFTER INSERT ON chunk_embeddings
                    BEGIN INSERT INTO bad_ref VALUES ('unknown'); END;
                """)
                with self.assertRaises(sqlite3.IntegrityError):
                    model.scores("查询", ["审批"], db=db)
                self.assertFalse(db.in_transaction)
                self.assertIsNone(db.execute("SELECT 1 FROM chunk_embeddings").fetchone())
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("DROP TRIGGER fail_cache")
                writer.commit()
                model.scores("查询", ["审批"], db=db)
                self.assertEqual(writer.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0], 1)

    def test_cache_write_respects_caller_rollback_then_fills_new_database(self):
        model, batches = embedder()
        with closing(sqlite3.connect(":memory:")) as db:
            Harness(db)
            db.execute("BEGIN")
            model.scores("查询", ["审批"], db=db)
            db.rollback()
            self.assertEqual(db.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0], 0)
        with closing(sqlite3.connect(":memory:")) as db:
            Harness(db)
            batches.clear()
            model.scores("查询", ["审批"], db=db)
            self.assertEqual(len(batches), 1)
            self.assertEqual(db.execute("SELECT count(*) FROM chunk_embeddings").fetchone()[0], 1)
