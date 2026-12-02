"""쿼리 임베딩 — onnxruntime(CPU) + FP32 ONNX.

Qdrant 컬렉션은 sentence-transformers `intfloat/multilingual-e5-small`로 적재되어 있다.
서빙에서는 torch 없이 같은 모델의 FP32 ONNX를 돌리고, sentence-transformers와 같은 방식
(attention mask 기준 mean pooling → L2 정규화)으로 문장 벡터를 만든다.

e5 규칙: 검색어는 "query: ", 문서는 "passage: " 접두사를 붙인다. 접두사는 이 모듈의 책임이다.
"""

import logging
import time
from functools import cache
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from tokenizers import Tokenizer

from app.core.config import get_settings

logger = logging.getLogger(__name__)

QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "
MAX_SEQ_LENGTH = 512
TOKENIZER_FILE = "tokenizer.json"


class Embedder(Protocol):
    """repository가 의존하는 최소 인터페이스. 테스트에서는 fake로 바꿔 끼운다."""

    @property
    def dim(self) -> int: ...

    def embed_query(self, text: str) -> list[float]: ...


class E5OnnxEmbedder:
    """multilingual-e5 계열 ONNX 임베더. InferenceSession.run은 스레드 안전하므로 1개를 공유한다."""

    def __init__(
        self, tokenizer_path: Path, onnx_path: Path, *, intra_op_threads: int | None = None
    ) -> None:
        self._tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self._tokenizer.enable_truncation(max_length=MAX_SEQ_LENGTH)
        pad_token = "<pad>"
        pad_id = self._tokenizer.token_to_id(pad_token)
        if pad_id is None:
            raise ValueError(f"Tokenizer has no {pad_token} token")
        self._tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)

        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if intra_op_threads is not None:
            options.intra_op_num_threads = intra_op_threads
        self._session = ort.InferenceSession(
            str(onnx_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._input_names = {i.name for i in self._session.get_inputs()}
        outputs = [o.name for o in self._session.get_outputs()]
        self._output_name = "last_hidden_state" if "last_hidden_state" in outputs else outputs[0]
        self._dim = int(self._session.get_outputs()[0].shape[-1])

    @property
    def dim(self) -> int:
        return self._dim

    def embed_query(self, text: str) -> list[float]:
        return self._embed([QUERY_PREFIX + text])[0].tolist()

    def embed_passage(self, text: str) -> list[float]:
        """문서 쪽 임베딩. 서빙에서는 쓰지 않고, 적재 벡터와의 일치 검증에 쓴다."""
        return self._embed([PASSAGE_PREFIX + text])[0].tolist()

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return self._embed([PASSAGE_PREFIX + t for t in texts]).tolist()

    def _embed(self, texts: list[str]) -> np.ndarray:
        encodings = self._tokenizer.encode_batch(texts)
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention_mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(input_ids)

        (hidden,) = self._session.run([self._output_name], feeds)  # (batch, seq, dim)
        mask = attention_mask[..., None].astype(hidden.dtype)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        return pooled / np.clip(norms, 1e-12, None)


def _resolve_model_files(model: str, onnx_file: str, model_dir: str | None) -> tuple[Path, Path]:
    if model_dir is not None:
        base = Path(model_dir)
        return base / TOKENIZER_FILE, base / onnx_file
    # HF 캐시(~/.cache/huggingface)에 받는다. 이미 있으면 다운로드하지 않는다.
    tokenizer_path = hf_hub_download(model, TOKENIZER_FILE)
    onnx_path = hf_hub_download(model, onnx_file)
    return Path(tokenizer_path), Path(onnx_path)


@cache
def get_embedder() -> E5OnnxEmbedder:
    """쿼리 임베더 (프로세스당 1개).

    모델 로드가 무거우므로 lifespan에서 threadpool로 미리 호출한다.
    """
    settings = get_settings()
    started = time.perf_counter()
    tokenizer_path, onnx_path = _resolve_model_files(
        settings.EMBEDDING_MODEL, settings.EMBEDDING_ONNX_FILE, settings.EMBEDDING_MODEL_DIR
    )
    embedder = E5OnnxEmbedder(
        tokenizer_path, onnx_path, intra_op_threads=settings.EMBEDDING_THREADS
    )
    logger.info(
        "embedding model loaded",
        extra={
            "model": settings.EMBEDDING_MODEL,
            "dim": embedder.dim,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        },
    )
    return embedder
