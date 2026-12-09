"""실제 사내 SOP 컬렉션(capa_sop) 검색. 키가 없으면 skip (conftest)."""

import pytest
from qdrant_client import AsyncQdrantClient, models

from app.core.config import Settings
from app.core.embeddings import E5OnnxEmbedder
from app.repositories.vector_search_repository import VectorSearchRepository
from app.schemas.vector_search import SopChunk

pytestmark = pytest.mark.anyio


async def test_sop_collection_is_alias(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 실제 컬렉션(capa_sop_<해시>)은 재적재마다 바뀌므로 alias를 설정해야 한다.
    response = await qdrant_client.get_aliases()
    aliases = {a.alias_name for a in response.aliases}

    assert qdrant_settings.QDRANT_COLLECTION_SOP in aliases


async def test_sop_collection_matches_embedder(
    qdrant_client: AsyncQdrantClient, embedder: E5OnnxEmbedder, qdrant_settings: Settings
) -> None:
    info = await qdrant_client.get_collection(qdrant_settings.QDRANT_COLLECTION_SOP)
    vectors = info.config.params.vectors

    assert vectors.size == embedder.dim
    assert vectors.distance == models.Distance.COSINE


async def test_sop_payload_matches_schema(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 적재 쪽이 payload 모양(kind = SOP 제목, location = 절 경로)을 바꾸면 여기서 잡는다.
    points, _ = await qdrant_client.scroll(
        qdrant_settings.QDRANT_COLLECTION_SOP, limit=50, with_payload=True
    )

    chunks = [SopChunk.model_validate(p.payload) for p in points]
    assert chunks
    assert all(c.title and c.text and c.location for c in chunks)
    # 절차 구역과 사례 구역이 둘 다 있다 (CAPA가 사례를 참고 사례로만 인용하는 근거)
    assert {c.is_case for c in chunks} == {True, False}


async def test_search_sop_finds_container_procedure(repository: VectorSearchRepository) -> None:
    hits = await repository.search_sop("분말 용기 개방 시간 기준", limit=5)

    assert len(hits) == 5
    assert hits == sorted(hits, key=lambda h: h.score, reverse=True)
    assert any(not h.chunk.is_case and "개방" in h.chunk.text for h in hits)
