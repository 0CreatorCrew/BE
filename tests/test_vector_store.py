"""실제 Qdrant로는 재현할 수 없는 경우만 (미설정, 접속 불가). 네트워크·모델 없이 항상 실행된다."""

import pytest
from qdrant_client import AsyncQdrantClient

from app.core.exceptions import VectorStoreNotConfiguredError, VectorStoreUnavailableError
from app.db import VectorDatabase
from app.repositories.vector_search_repository import VectorSearchRepository

pytestmark = [
    pytest.mark.anyio,
    # 닿지 않는 로컬 주소를 쓰므로 qdrant-client의 http 경고·버전 확인 실패 경고는 의도된 것
    pytest.mark.filterwarnings("ignore:Api key is used with an insecure connection"),
    pytest.mark.filterwarnings("ignore:Failed to obtain server version"),
]


class FakeEmbedder:
    dim = 4

    def __init__(self) -> None:
        self.queries: list[str] = []

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return [1.0, 0.0, 0.0, 0.0]


def test_vector_database_without_connect_raises() -> None:
    db = VectorDatabase()

    assert not db.configured
    with pytest.raises(VectorStoreNotConfiguredError):
        _ = db.client


async def test_vector_database_disconnect_resets_state() -> None:
    db = VectorDatabase()
    db.connect("http://127.0.0.1:1", "dummy", timeout=1)
    assert db.configured

    await db.disconnect()

    assert not db.configured
    await db.disconnect()  # 두 번 호출해도 안전


async def test_unreachable_qdrant_raises_unavailable() -> None:
    client = AsyncQdrantClient(url="http://127.0.0.1:1", timeout=1, check_compatibility=False)
    embedder = FakeEmbedder()
    repository = VectorSearchRepository(client, embedder, kgmp_collection="kgmp")
    try:
        with pytest.raises(VectorStoreUnavailableError):
            await repository.search_kgmp("변경관리")
    finally:
        await client.close()

    # repository는 원문 쿼리를 넘기고, e5 접두사는 embedder가 붙인다.
    assert embedder.queries == ["변경관리"]
