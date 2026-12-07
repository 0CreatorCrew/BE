"""실제 KGMP 컬렉션 검색."""

import pytest
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from app.core.config import Settings
from app.core.embeddings import E5OnnxEmbedder
from app.db import vector_database
from app.main import app, lifespan
from app.repositories.vector_search_repository import (
    VectorSearchRepository,
    get_vector_search_repository,
)
from app.schemas.vector_search import KgmpKind

pytestmark = pytest.mark.anyio


async def test_kgmp_collection_is_alias(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 재적재마다 바뀌는 실제 컬렉션 이름(capa_kgmp_<해시>)이 아니라 alias를 설정해야 한다.
    response = await qdrant_client.get_aliases()
    aliases = {a.alias_name: a.collection_name for a in response.aliases}

    assert qdrant_settings.QDRANT_COLLECTION_KGMP in aliases, (
        f"'{qdrant_settings.QDRANT_COLLECTION_KGMP}' is not a Qdrant alias. "
        "적재 쪽에서 alias를 새 컬렉션에 붙여야 한다 (AGENTS.md 'Vector Search' 참고)"
    )


async def test_kind_values_match_enum(
    qdrant_client: AsyncQdrantClient, qdrant_settings: Settings
) -> None:
    # 적재 쪽에서 kind 값을 바꾸면 kinds 필터가 조용히 0건이 되므로 여기서 먼저 잡는다.
    collection = qdrant_settings.QDRANT_COLLECTION_KGMP
    facet = await qdrant_client.facet(collection, "kind", exact=True)
    info = await qdrant_client.get_collection(collection)

    assert {hit.value for hit in facet.hits} == {k.value for k in KgmpKind}
    assert sum(hit.count for hit in facet.hits) == info.points_count  # 모든 point에 kind가 있다


async def test_collection_matches_embedder(
    qdrant_client: AsyncQdrantClient, embedder: E5OnnxEmbedder, qdrant_settings: Settings
) -> None:
    info = await qdrant_client.get_collection(qdrant_settings.QDRANT_COLLECTION_KGMP)
    vectors = info.config.params.vectors

    assert vectors.size == embedder.dim
    assert vectors.distance == models.Distance.COSINE


@pytest.mark.parametrize(
    ("query", "expected_chunk_id"),
    [
        ("인체조직 및 세포의 공여부터 완제의약품 제조단위까지 추적관리", "KGMP-p91-s8"),
        ("출하 전에 제조기록서와 함께 일탈 및 기준일탈 보고서를 검토", "KGMP-p253-s14"),
        ("변경관리는 지식관리와 의약품품질시스템에 따라 처리", "KGMP-p222-s14"),
        ("예상 수율을 크게 벗어난 일탈의 기록과 조사", "KGMP-p322-s7"),
        ("신청서 첨부자료의 종류나 범위가 규정에 적합하지 않을 때", "MFDS-2026-74-p52-s10"),
    ],
)
async def test_search_kgmp_finds_expected_chunk(
    repository: VectorSearchRepository, query: str, expected_chunk_id: str
) -> None:
    hits = await repository.search_kgmp(query, limit=5)

    assert expected_chunk_id in [h.chunk.chunk_id for h in hits]


async def test_search_kgmp_orders_by_score_and_respects_limit(
    repository: VectorSearchRepository,
) -> None:
    hits = await repository.search_kgmp("제조공정 중 일탈 조사", limit=7)

    assert len(hits) == 7
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)


async def test_search_kgmp_score_threshold(repository: VectorSearchRepository) -> None:
    hits = await repository.search_kgmp("제조공정 중 일탈 조사", limit=50)
    threshold = hits[5].score  # 상위 몇 개만 남도록

    filtered = await repository.search_kgmp(
        "제조공정 중 일탈 조사", limit=50, score_threshold=threshold
    )

    assert 0 < len(filtered) < len(hits)
    assert all(h.score >= threshold for h in filtered)


async def test_search_kgmp_parses_payload(repository: VectorSearchRepository) -> None:
    hits = await repository.search_kgmp(
        "인체조직 및 세포의 공여부터 완제의약품 제조단위까지 추적관리", limit=1
    )
    chunk = hits[0].chunk

    assert chunk.chunk_id == "KGMP-p91-s8"
    assert chunk.kind == KgmpKind.MANUFACTURE
    assert chunk.document_id
    assert chunk.location.startswith("PDF ")
    assert chunk.text
    assert chunk.clause_context, "상위 조항 정보가 있어야 한다"
    assert all(c.id and c.text for c in chunk.clause_context)


@pytest.mark.parametrize("kind", list(KgmpKind))
async def test_search_kgmp_filters_by_kind(
    repository: VectorSearchRepository, kind: KgmpKind
) -> None:
    hits = await repository.search_kgmp("제출 자료와 시험 기록", limit=10, kinds=[kind])

    assert len(hits) == 10
    assert {h.chunk.kind for h in hits} == {kind.value}


async def test_search_kgmp_with_all_kinds_equals_no_filter(
    repository: VectorSearchRepository,
) -> None:
    query = "제출 자료와 시험 기록"
    unfiltered = await repository.search_kgmp(query, limit=10)
    filtered = await repository.search_kgmp(query, limit=10, kinds=list(KgmpKind))

    assert [h.point_id for h in filtered] == [h.point_id for h in unfiltered]


async def test_generic_search_matches_kgmp_search(
    repository: VectorSearchRepository, qdrant_settings: Settings
) -> None:
    query = "변경관리 절차"
    points = await repository.search(qdrant_settings.QDRANT_COLLECTION_KGMP, query, limit=5)
    hits = await repository.search_kgmp(query, limit=5)

    assert [p.id for p in points] == [h.point_id for h in hits]
    assert all(p.vector is None for p in points)


async def test_search_missing_collection_raises_not_found(
    repository: VectorSearchRepository,
) -> None:
    with pytest.raises(UnexpectedResponse) as exc_info:
        await repository.search("no_such_collection", "변경관리")

    assert exc_info.value.status_code == 404


async def test_filter_on_unindexed_field_is_rejected(
    repository: VectorSearchRepository, qdrant_settings: Settings
) -> None:
    # strict mode: payload 인덱스가 없는 필드(heading 등)로는 필터할 수 없다.
    # KGMP에서 필터 가능한 필드는 kind / document_id뿐이다.
    heading_filter = models.Filter(
        must=[models.FieldCondition(key="heading", match=models.MatchValue(value="13. 변경 관리"))]
    )
    with pytest.raises(UnexpectedResponse) as exc_info:
        await repository.search(
            qdrant_settings.QDRANT_COLLECTION_KGMP, "변경관리", query_filter=heading_filter
        )

    assert exc_info.value.status_code == 400


async def test_lifespan_connects_shared_client(
    qdrant_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """lifespan이 공용 클라이언트를 열고, 그것으로 조립한 repository가 동작하고, 종료 시 닫힌다."""
    # Qdrant만 실제로. DB·Postgres 메모리는 끈다 (로컬 DB 상태와 무관하게).
    settings = qdrant_settings.model_copy(
        update={"POSTGRES_HOST": None, "AGENT_MEMORY_BACKEND": "memory"}
    )
    monkeypatch.setattr("app.main.get_settings", lambda: settings)
    async with lifespan(app):
        assert vector_database.configured
        repository = get_vector_search_repository(qdrant_settings)
        hits = await repository.search_kgmp("변경관리 절차", limit=3)
        assert len(hits) == 3

    assert not vector_database.configured
