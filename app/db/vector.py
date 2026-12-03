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

    @propertyhttps://cat.jp2.as.criteo.com/delivery/ck.php?cppv=3&cpp=MyCKy1iy80gfwjigM_SQ56beUw7UvydKv-qb4xKiyfDEKVi6Dxywby_iNc7jLIM537KYdF79KeiQZbEH6_L3uLOW0savXFRS0m20KRpEutc1R9cbJybhjGD4qSJGZY4fq9fsv6a5FWp76bBKku37iYpgeDxdJOSqIuwFChrlkOgFErvO4Q15Lq7shPL1aNeoMnnR471bqaxBSF4eCUgcfQzuvgq2XeZtkzhYQl0i0kMBbSIGMYzYyIrEN_oUAa08mWHe9ai7MNBJ3NWVp-TfSJ-gQ_whzIEeTgpGLMVLhF1uR7t9h0XMyP9vaGv8VAQhBQNeXehrSY-9dkLthyWjyX0yT04nKU6-F1ISSnymHd6-Zm6h9_0OfVqRPwvFEWBexUjksen_4syY_CI7-2luh3UaHBacdI3SJI4erGlFxQjEzDTSuc1B0opPADvZqEiq1pN7am2yhCquHwTVF8gVyK2_Ko9osOBCWjcoxAVt6lDlGFQ_y1FhlfJTKbl2-klraZPZlEUnDZWsi4aRcG748zUD5JbeBslHtK8NBJyotu67fGQ0d0C3vbGkuik0IGElgSs-zJHB16lYQ_3C_BZvfrpStU2NT_RW-Ul32ADjrIJtDcpzXZNgEWJi-9WCCc3D9RZDQcHPRZbIYiakwVkXoDDqsg4Hf34MvjJldBFs7klAf9AaHhc1vy-Hp6ta_0lgVpQAGC-RNBdogtcWl7Tvo95CTuU&maxdest=https%3A%2F%2Fhearheart.com%2Fplaylist%2F3644%2F7565%2F%3Fp_id%3Dcri035%26utm_source%3Dcriteo%26utm_medium%3Ddisplay%26utm_campaign%3D01.CCA_MO%2520%25EC%259D%25BC%25EB%25B0%2598%25ED%2598%2595%26utm_id%3D561986%26cto_pld%3DuqAsNqOcAQDqW9DkxwIHrQ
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
