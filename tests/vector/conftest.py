"""실제 Qdrant Cloud(.env의 QDRANT_*) + 실제 e5-small FP32 ONNX로 테스트. 키가 없으면 skip.

첫 실행 시 임베딩 모델(~470MB)을 HF 캐시(~/.cache/huggingface)에 받는다.
Qdrant 키는 읽기 전용이므로 이 테스트들은 데이터를 바꾸지 않는다.
"""

from collections.abc import AsyncIterator

import pytest
from qdrant_client import AsyncQdrantClient

from app.core.config import Settings, get_settings
from app.core.embeddings import E5OnnxEmbedder, get_embedder
from app.db import VectorDatabase
from app.repositories.vector_search_repository import VectorSearchRepository


@pytest.fixture(scope="session")
def qdrant_settings() -> Settings:
    settings = get_settings()
    if not settings.qdrant_configured:
        pytest.skip("QDRANT_URL / QDRANT_API_KEY are not set")
    return settings


@pytest.fixture(scope="session")
def embedder(qdrant_settings: Settings) -> E5OnnxEmbedder:
    return get_embedder()


@pytest.fixture
async def qdrant_client(qdrant_settings: Settings) -> AsyncIterator[AsyncQdrantClient]:
    # anyio 테스트마다 이벤트 루프가 달라 클라이언트(httpx 풀)는 테스트 단위로 열고 닫는다.
    db = VectorDatabase()
    db.connect(
        qdrant_settings.QDRANT_URL,
        qdrant_settings.QDRANT_API_KEY.get_secret_value(),
        timeout=qdrant_settings.QDRANT_TIMEOUT_SECONDS,
    )
    yield db.client
    await db.disconnect()


@pytest.fixture
def repository(
    qdrant_client: AsyncQdrantClient, embedder: E5OnnxEmbedder, qdrant_settings: Settings
) -> VectorSearchRepository:
    return VectorSearchRepository(
        qdrant_client,
        embedder,
        kgmp_collection=qdrant_settings.QDRANT_COLLECTION_KGMP,
        reason_collection=qdrant_settings.QDRANT_COLLECTION_REASON,
        sop_collection=qdrant_settings.QDRANT_COLLECTION_SOP,
    )
