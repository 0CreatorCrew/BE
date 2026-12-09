import pytest

from app.agents.tools import document_tools
from app.schemas.vector_search import (
    ClauseContext,
    KgmpChunk,
    KgmpKind,
    KgmpSearchHit,
    SopChunk,
    SopSearchHit,
)

SOP_TITLE = "타정 수율 일탈 대응 표준작업절차서"


class FakeKgmp:
    """KGMP·SOP 가짜 저장소. SOP는 `sop_ids`(chunk_id → 절 경로)가 있을 때만 결과를 낸다."""

    def __init__(
        self, chunk_ids: list[str], warning: str = "", sop_ids: dict[str, str] | None = None
    ) -> None:
        self.chunk_ids = chunk_ids
        self.warning = warning
        self.sop_ids = sop_ids or {}

    async def search_sop(self, query, *, limit, score_threshold=None):
        return [
            SopSearchHit(
                point_id=100 + i,
                score=0.88 - i * 0.01,
                chunk=SopChunk.model_validate(
                    {
                        "id": chunk_id,
                        "kind": SOP_TITLE,
                        "location": location,
                        "text": "혼합분말은 밀폐 용기로 대기하고 개방 3분 이내에 투입한다.",
                    }
                ),
            )
            for i, (chunk_id, location) in enumerate(self.sop_ids.items())
        ]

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
    """문서 검색 툴이 가짜 저장소를 쓰게 한다.
    `kgmp(["KGMP-1"], warning=..., sop_ids={"SOP-SOP-8": "3. 작업 절차 > 3.6 …"})`."""

    def use(chunk_ids: list[str], warning: str = "", sop_ids: dict[str, str] | None = None) -> None:
        monkeypatch.setattr(
            document_tools,
            "get_vector_search_repository",
            lambda _settings: FakeKgmp(chunk_ids, warning, sop_ids),
        )

    return use
