"""서빙 임베딩(onnxruntime FP32)이 컬렉션 적재 벡터(sentence-transformers)와 같은지 확인한다."""

import numpy as np
import pytest
from qdrant_client import AsyncQdrantClient

from app.core.config import Settings
from app.core.embeddings import E5OnnxEmbedder

pytestmark = pytest.mark.anyio

# 허가·심사 고시(앞쪽 id)와 GMP 고시(뒤쪽 id)에서 고루 뽑은 point
SAMPLE_POINT_IDS = [10, 600, 3000, 5000, 6500]


def _document_text(payload: dict) -> str:
    """적재 시 임베딩한 문서 텍스트: 상위 조항 텍스트 + 본문을 줄바꿈으로 연결."""
    return "\n".join([c["text"] for c in payload["clause_context"]] + [payload["text"]])


def _cosine(a: list[float], b: list[float]) -> float:
    va, vb = np.asarray(a), np.asarray(b)
    return float(va @ vb / (np.linalg.norm(va) * np.linalg.norm(vb)))


async def test_passage_embedding_matches_stored_vectors(
    qdrant_client: AsyncQdrantClient, embedder: E5OnnxEmbedder, qdrant_settings: Settings
) -> None:
    points = await qdrant_client.retrieve(
        qdrant_settings.QDRANT_COLLECTION_KGMP,
        ids=SAMPLE_POINT_IDS,
        with_payload=True,
        with_vectors=True,
    )
    assert len(points) == len(SAMPLE_POINT_IDS)

    for point in points:
        ours = embedder.embed_passage(_document_text(point.payload))
        assert _cosine(ours, point.vector) >= 0.999, point.payload["id"]


def test_query_embedding_is_normalized_384d(embedder: E5OnnxEmbedder) -> None:
    vector = embedder.embed_query("제조공정 일탈 조사")

    assert embedder.dim == 384
    assert len(vector) == 384
    assert np.linalg.norm(vector) == pytest.approx(1.0, abs=1e-5)


def test_query_embedding_is_deterministic(embedder: E5OnnxEmbedder) -> None:
    assert embedder.embed_query("변경관리 절차") == embedder.embed_query("변경관리 절차")


def test_query_and_passage_prefixes_differ(embedder: E5OnnxEmbedder) -> None:
    # e5는 query:/passage: 접두사로 구분한다. 접두사가 빠지면 두 벡터가 같아진다.
    text = "변경관리 절차"
    assert embedder.embed_query(text) != embedder.embed_passage(text)


def test_long_input_is_truncated(embedder: E5OnnxEmbedder) -> None:
    vector = embedder.embed_query("일탈 조사 " * 2000)  # 512 토큰을 훨씬 넘는다

    assert len(vector) == 384
    assert np.linalg.norm(vector) == pytest.approx(1.0, abs=1e-5)


def test_batch_embedding_matches_single(embedder: E5OnnxEmbedder) -> None:
    # 패딩이 섞인 배치에서도 mean pooling이 패딩 토큰을 제외하는지
    texts = ["짧은 문장", "이것은 패딩이 생기도록 훨씬 더 길게 쓴 두 번째 문장입니다"]
    batch = embedder.embed_passages(texts)

    for text, vector in zip(texts, batch, strict=True):
        assert _cosine(vector, embedder.embed_passage(text)) == pytest.approx(1.0, abs=1e-5)
