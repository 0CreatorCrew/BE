from qdrant_client import AsyncQdrantClient

from app.core.exceptions import VectorStoreNotConfiguredError


class VectorDatabase:
    """Qdrant AsyncQdrantClient 홀더. lifespan에서 워커당 1번 connect / 종료 시 disconnect 한다.

    클라이언트는 내부 httpx 커넥션 풀을 가진 장수 객체라 요청마다 만들지 않는다.
    생성 시 접속하지 않으므로 Qdrant가 꺼져 있어도 서버는 뜬다.
    """

    def __init__(self) -> None:
        self._client: AsyncQdrantClient | None = None

    @property
    def configured(self) -> bool:
        return self._client is not None

    @property
    def client(self) -> AsyncQdrantClient:
        if self._client is None:
            raise VectorStoreNotConfiguredError()
        return self._client

    def connect(self, url: str, api_key: str, *, timeout: int) -> None:
        self._client = AsyncQdrantClient(url=url, api_key=api_key, timeout=timeout)

    async def disconnect(self) -> None:
        if self._client is not None:
            await self._client.close()
        self._client = None


vector_database = VectorDatabase()
