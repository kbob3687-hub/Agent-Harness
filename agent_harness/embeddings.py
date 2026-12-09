"""Local Chinese BGE vectors with a pinned ONNX model."""

from collections import OrderedDict
from concurrent.futures import Future
from hashlib import sha256
from itertools import groupby
import json
from threading import Lock


class BgeEmbedder:
    repository = "Xenova/bge-small-zh-v1.5"
    revision = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
    name = f"{repository}@{revision}/model_quantized.onnx"

    batch_size = 16
    cache_size = 4096

    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        self.np = np
        self._cache = OrderedDict()
        self._inflight = {}
        self._cache_lock = Lock()
        try:
            tokenizer, model = (
                hf_hub_download(self.repository, file, revision=self.revision)
                for file in ("tokenizer.json", "onnx/model_quantized.onnx")
            )
        except Exception as error:
            raise ValueError(
                f"无法加载本地向量模型 {self.name}：{type(error).__name__}"
            ) from error
        self.tokenizer = Tokenizer.from_file(tokenizer)
        self.tokenizer.enable_padding()
        self.tokenizer.enable_truncation(max_length=512)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            model, sess_options=options, providers=["CPUExecutionProvider"]
        )

    def _encode(self, texts):
        encodings = self.tokenizer.encode_batch(list(texts))
        inputs = {
            name: self.np.asarray(
                [getattr(item, attr) for item in encodings], dtype="int64"
            )
            for name, attr in (
                ("input_ids", "ids"),
                ("attention_mask", "attention_mask"),
                ("token_type_ids", "type_ids"),
            )
        }
        hidden = self.session.run(
            None, {i.name: inputs[i.name] for i in self.session.get_inputs()}
        )[0]
        cls = hidden[:, 0]
        return cls / self.np.maximum(
            self.np.linalg.norm(cls, axis=1, keepdims=True), 1e-12
        )

    def _encode_missing(self, missing, vectors):
        # Separate length bands even when all misses would fit in one batch.
        ordered = sorted(missing.items(), key=lambda item: len(item[1]))
        for _, band in groupby(ordered, key=lambda item: min(len(item[1]), 512).bit_length()):
            items = list(band)
            for start in range(0, len(items), self.batch_size):
                batch = items[start:start + self.batch_size]
                encoded = self._encode([body for _, body in batch])
                for (digest, _), vector in zip(batch, encoded, strict=True):
                    vectors[digest] = vector.astype("<f4", copy=True)

    def _remember(self, digest, vector):
        key = self.name, digest
        self._cache[key] = vector
        self._cache.move_to_end(key)
        if len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)

    def _fill_vectors(self, unique, vectors):
        owned, waiting = {}, {}
        with self._cache_lock:
            for digest in unique:
                key = self.name, digest
                if digest not in vectors and key in self._cache:
                    vectors[digest] = self._cache[key]
                if digest in vectors:
                    self._remember(digest, vectors[digest])
                elif key in self._inflight:
                    waiting[digest] = self._inflight[key]
                else:
                    self._inflight[key] = owned[digest] = Future()

        # Publish our own misses before waiting for work owned by another request.
        try:
            self._encode_missing({digest: unique[digest] for digest in owned}, vectors)
        except BaseException as error:
            with self._cache_lock:
                for digest, future in owned.items():
                    del self._inflight[self.name, digest]
                    future.set_exception(error)
            raise
        with self._cache_lock:
            for digest, future in owned.items():
                self._remember(digest, vectors[digest])
                del self._inflight[self.name, digest]
                future.set_result(vectors[digest])
        for digest, future in waiting.items():
            vectors[digest] = future.result()

    def scores(self, query, bodies, db=None):
        digests = []
        unique = {}
        for body in bodies:
            digest = sha256(body.encode("utf-8")).hexdigest()
            digests.append(digest)
            unique[digest] = body
        if not digests:
            return []

        with self._cache_lock:
            vectors = {digest: self._cache[self.name, digest] for digest in unique
                       if (self.name, digest) in self._cache}
        stored = set()
        if db is not None:
            # A memory hit may still be absent from this database (or rolled back).
            rows = db.execute(
                """SELECT text_sha256, CASE WHEN text_sha256 IN (SELECT value FROM json_each(?))
                          THEN vector END FROM chunk_embeddings
                   WHERE model_name=? AND text_sha256 IN (SELECT value FROM json_each(?))""",
                (json.dumps(list(unique.keys() - vectors.keys())), self.name, json.dumps(list(unique))),
            )
            for digest, blob in rows:
                stored.add(digest)
                if blob is not None:
                    vectors[digest] = self.np.frombuffer(blob, dtype="<f4")

        self._fill_vectors(unique, vectors)

        if db is not None and (new := unique.keys() - stored):
            # A savepoint commits cache-only work and respects an outer transaction.
            db.execute("SAVEPOINT embed_chunks")
            try:
                db.executemany(
                    "INSERT OR IGNORE INTO chunk_embeddings(model_name,text_sha256,vector) VALUES(?,?,?)",
                    ((self.name, digest, vectors[digest].tobytes()) for digest in new),
                )
                db.execute("RELEASE embed_chunks")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK TO embed_chunks")
                    db.execute("RELEASE embed_chunks")
                raise

        instruction = "为这个句子生成表示以用于检索相关文章："
        query_vector = self._encode([instruction + query])[0]
        return (self.np.stack([vectors[digest] for digest in digests]) @ query_vector).tolist()
