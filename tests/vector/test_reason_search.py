"""실제 원인 논문 컬렉션(capa_reason) 검색. 키가 없으면 skip (conftest)."""

import pytest
from qdrant_client import AsyncQdrantClient, models

from app.core.config import Settings
from app.core.embeddings import E5OnnxEmbedder
from app.repositories.vector_search_repository import VectorSearchRepository
from app.schemas.vector_search import ReasonChunk

pytestmark = pytest.mark.anyio


async def test_reason_collection_is_alias(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 실제 컬렉션(capa_reason_<해시>)은 재적재마다 바뀌므로 alias를 설정해야 한다.
    response = await qdrant_client.get_aliases()
    aliases = {a.alias_name for a in response.aliases}

    assert qdrant_settings.QDRANT_COLLECTION_REASON in aliases


async def test_reason_collection_matches_embedder(
    qdrant_client: AsyncQdrantClient, embedder: E5OnnxEmbedder, qdrant_settings: Settings
) -> None:
    info = await qdrant_client.get_collection(qdrant_settings.QDRANT_COLLECTION_REASON)
    vectors = info.config.params.vectors

    assert vectors.size == embedder.dim
    assert vectors.distance == models.Distance.COSINE


async def test_reason_payload_matches_schema(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 적재 쪽이 payload 모양(kind = 논문 제목, heading = "제목 · 저자")을 바꾸면 여기서 잡는다.
    points, _ = await qdrant_client.scroll(
        qdrant_settings.QDRANT_COLLECTION_REASON, limit=20, with_payload=True
    )

    assert points
    for point in points:
        chunk = ReasonChunk.model_validate(point.payload)
        assert chunk.title and chunk.text and chunk.location
        assert chunk.heading.startswith(chunk.title)
        assert chunk.authors


@pytest.mark.parametrize(
    ("query", "title_word"),
    [
        ("moisture content of pharmaceutical powder during tableting", "Moisture"),
        ("relative humidity effect on chewable tablet hardness", "humidity"),
    ],
)
async def test_search_reason_finds_paper(
    repository: VectorSearchRepository, query: str, title_word: str
) -> None:
    hits = await repository.search_reason(query, limit=3)

    assert len(hits) == 3
    assert title_word.lower() in hits[0].chunk.title.lower()
    assert hits == sorted(hits, key=lambda h: h.score, reverse=True)


async def test_search_reason_accepts_korean_query(repository: VectorSearchRepository) -> None:
    # 본문은 영어지만 다국어 e5라 한국어 질의로도 결과가 나온다 (순위 품질은 영어 질의가 낫다).
    hits = await repository.search_reason("타정 중 분말 수분과 습도의 영향", limit=3)

    assert hits
    assert all(h.chunk.authors for h in hits)
