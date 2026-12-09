"""Qdrant 벡터 검색 (읽기 전용). 에이전트 Tool과 서비스가 공용으로 쓴다.

- 컬렉션(alias): KGMP 고시 `capa_kgmp`(`search_kgmp`),
  수율 일탈 원인 논문 `capa_reason`(`search_reason`), 사내 SOP `capa_sop`(`search_sop`).
- 검색어 임베딩은 `Embedder`(e5 "query: " 접두사 포함)가,
  검색은 `AsyncQdrantClient.query_points`가 한다.
- 로그에는 검색어·payload를 남기지 않는다 (컬렉션, limit, 결과 수, 소요 시간만).
"""

import logging
import time

import anyio
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from app.core.config import Settings
from app.core.embeddings import Embedder, get_embedder
from app.core.exceptions import VectorStoreUnavailableError
from app.db.vector import vector_database
from app.schemas.vector_search import (
    KgmpChunk,
    KgmpKind,
    KgmpSearchHit,
    ReasonChunk,
    ReasonSearchHit,
    SopChunk,
    SopSearchHit,
)

logger = logging.getLogger(__name__)

# 이 상태 코드는 일시 장애로 보고 VectorStoreUnavailableError로 바꾼다. 나머지 4xx(없는 컬렉션,
# 인덱스 없는 필드로 필터 등)는 설정/코드 문제이므로 UnexpectedResponse 그대로 올린다.
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}


class VectorSearchRepository:
    def __init__(
        self,
        client: AsyncQdrantClient,
        embedder: Embedder,
        *,
        kgmp_collection: str,
        reason_collection: str = "capa_reason",
        sop_collection: str = "capa_sop",
    ) -> None:
        self._client = client
        self._embedder = embedder
        self._kgmp_collection = kgmp_collection
        self._reason_collection = reason_collection
        self._sop_collection = sop_collection

    async def search(
        self,
        collection: str,
        query: str,
        *,
        limit: int = 5,
        score_threshold: float | None = None,
        query_filter: models.Filter | None = None,
    ) -> list[models.ScoredPoint]:
        """컬렉션과 무관한 범용 dense 검색. 결과는 점수 내림차순, payload 포함, 벡터 미포함.

        Qdrant Cloud 컬렉션은 strict mode라 payload 인덱스가 없는 필드로 필터하면 400이 난다
        (KGMP 컬렉션은 `kind`, `document_id`만 인덱스가 있다).
        """
        started = time.perf_counter()
        # 임베딩은 CPU 작업(수십 ms)이라 이벤트 루프 밖 스레드에서 돌린다.
        vector = await anyio.to_thread.run_sync(self._embedder.embed_query, query)
        try:
            response = await self._client.query_points(
                collection_name=collection,
                query=vector,
                query_filter=query_filter,
                limit=limit,
                score_threshold=score_threshold,
                with_payload=True,
                with_vectors=False,
            )
        except ResponseHandlingException as exc:
            logger.warning(
                "vector search failed",
                extra={"collection": collection, "error_type": type(exc).__name__},
            )
            raise VectorStoreUnavailableError() from exc
        except UnexpectedResponse as exc:
            if exc.status_code not in _TRANSIENT_STATUS:
                raise
            logger.warning(
                "vector search failed",
                extra={
                    "collection": collection,
                    "error_type": type(exc).__name__,
                    "status_code": exc.status_code,
                },
            )
            raise VectorStoreUnavailableError() from exc

        points = response.points
        logger.debug(
            "vector search finished",
            extra={
                "collection": collection,
                "limit": limit,
                "hits": len(points),
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return points

    async def search_kgmp(
        self,
        query: str,
        *,
        limit: int = 5,
        score_threshold: float | None = None,
        kinds: list[KgmpKind] | None = None,
    ) -> list[KgmpSearchHit]:
        """KGMP 고시(GMP 고시 / 허가·심사 고시) 검색. `kinds`로 고시 종류를 좁힐 수 있다."""
        query_filter = None
        if kinds:
            query_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="kind", match=models.MatchAny(any=[k.value for k in kinds])
                    )
                ]
            )
        points = await self.search(
            self._kgmp_collection,
            query,
            limit=limit,
            score_threshold=score_threshold,
            query_filter=query_filter,
        )
        return [
            KgmpSearchHit(
                point_id=p.id,
                score=p.score,
                chunk=KgmpChunk.model_validate(p.payload or {}),
            )
            for p in points
        ]

    async def search_reason(
        self,
        query: str,
        *,
        limit: int = 5,
        score_threshold: float | None = None,
    ) -> list[ReasonSearchHit]:
        """수율 일탈 원인 논문(영어) 검색. 필터 없이 전체 논문에서 찾는다."""
        points = await self.search(
            self._reason_collection, query, limit=limit, score_threshold=score_threshold
        )
        return [
            ReasonSearchHit(
                point_id=p.id,
                score=p.score,
                chunk=ReasonChunk.model_validate(p.payload or {}),
            )
            for p in points
        ]

    async def search_sop(
        self,
        query: str,
        *,
        limit: int = 5,
        score_threshold: float | None = None,
    ) -> list[SopSearchHit]:
        """사내 SOP 검색. 필터 없이 전체 절에서 찾는다 (인덱스는 `source`뿐)."""
        points = await self.search(
            self._sop_collection, query, limit=limit, score_threshold=score_threshold
        )
        return [
            SopSearchHit(
                point_id=p.id,
                score=p.score,
                chunk=SopChunk.model_validate(p.payload or {}),
            )
            for p in points
        ]


def get_vector_search_repository(settings: Settings) -> VectorSearchRepository:
    """lifespan이 만든 공용 클라이언트·임베더로 repository를 조립한다.

    HTTP 요청 밖(에이전트 Tool 등)에서 쓰는 진입점. 미설정이면 VectorStoreNotConfiguredError.
    """
    return VectorSearchRepository(
        vector_database.client,
        get_embedder(),
        kgmp_collection=settings.QDRANT_COLLECTION_KGMP,
        reason_collection=settings.QDRANT_COLLECTION_REASON,
        sop_collection=settings.QDRANT_COLLECTION_SOP,
    )
