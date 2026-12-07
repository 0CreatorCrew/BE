import pytest

from app.agents.tools import document_tools
from app.schemas.vector_search import ClauseContext, KgmpChunk, KgmpKind, KgmpSearchHit


class FakeKgmp:
    def __init__(self, chunk_ids: list[str], warning: str = "") -> None:
        self.chunk_ids = chunk_ids
        self.warning = warning

    async def search_kgmp(self, query, *, limit, kinds=None, score_threshold=None):
        return [
            KgmpSearchHit(
                point_id=i,
                score=0.9 - i * 0.01,
                chunk=KgmpChunk(
                    id=chunk_id,
                    kind=KgmpKind.MANUFACTURE.value,
                    document_id="doc-1",
                    location=f"PDF {100 + i}쪽",
                    heading="원료 보관",
                    text="분말은 밀폐 용기에 보관하고 개방 시간을 기록한다.",
                    warning=self.warning,
                    clause_context=[ClauseContext(id="c", text="[별표 1]")],
                ),
            )
            for i, chunk_id in enumerate(self.chunk_ids)
        ]


@pytest.fixture
def kgmp(monkeypatch: pytest.MonkeyPatch):
    """`search_regulation`이 가짜 KGMP 저장소를 쓰게 한다. `kgmp(["KGMP-1"], warning=...)`."""

    def use(chunk_ids: list[str], warning: str = "") -> None:
        monkeypatch.setattr(
            document_tools,
            "get_vector_search_repository",
            lambda _settings: FakeKgmp(chunk_ids, warning),
        )

    return use
