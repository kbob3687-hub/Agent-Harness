"""Local Chinese BGE vectors with a pinned ONNX model."""

from functools import lru_cache


class BgeEmbedder:
    repository = "Xenova/bge-small-zh-v1.5"
    revision = "75c43b069aac4d136ba6bc1122f995fedcfd2781"
    name = f"{repository}@{revision}/model_quantized.onnx"

    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        self.np = np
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

    @lru_cache(maxsize=64)
    def _documents(self, bodies):
        return self._encode(bodies)

    def scores(self, query, bodies):
        instruction = "为这个句子生成表示以用于检索相关文章："
        return (
            self._documents(tuple(bodies)) @ self._encode([instruction + query])[0]
        ).tolist()
