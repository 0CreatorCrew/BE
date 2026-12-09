"""규정·논문·SOP 검색 툴. 결과 변환은 가짜 repository로, 미설정 시 동작은 실제 홀더로 확인
(네트워크 없음).

실제 Qdrant 검색은 tests/vector/test_regulation_tool.py·test_reason_search.py·test_sop_search.py.
"""

import pytest

from app.agents.tools import parse_tool_error, search_literature, search_regulation, search_sop
from app.agents.tools.document_tools import (
    LITERATURE_NO_RESULTS_MESSAGE,
    LITERATURE_UNAVAILABLE_MESSAGE,
    NO_RESULTS_MESSAGE,
    SOP_NO_RESULTS_MESSAGE,
    SOP_UNAVAILABLE_MESSAGE,
    UNAVAILABLE_MESSAGE,
    search_literature_docs,
    search_regulation_docs,
    search_sop_docs,
)
from app.schemas.vector_search import (
    ClauseContext,
    KgmpChunk,
    KgmpKind,
    KgmpSearchHit,
    ReasonChunk,
    ReasonSearchHit,
    SopChunk,
    SopSearchHit,
)

pytestmark = pytest.mark.anyio


class _FakeRepository:
    def __init__(self, *, empty: bool = False) -> None:
        self.calls: list[dict] = []
        self.thresholds: list[float | None] = []
        self.empty = empty

    async def search_kgmp(self, query, *, limit, kinds=None, score_threshold=None):
        self.calls.append({"query": query, "limit": limit, "kinds": kinds})
        self.thresholds.append(score_threshold)
        if self.empty:
            return []
        return [
            KgmpSearchHit(
                point_id=1,
                score=0.87654,
                chunk=KgmpChunk(
                    id="KGMP-p311-s5",
                    kind=KgmpKind.MANUFACTURE.value,
                    document_id="doc-1",
                    location="PDF 311쪽",
                    heading="4.7 공정 관리",
                    text="가" * 1000,
                    clause_context=[ClauseContext(id="c1", text="[별표 17] 4.7 다.")],
                ),
            )
        ]


async def test_search_regulation_docs_formats_hits() -> None:
    repository = _FakeRepository()

    result = await search_regulation_docs(repository, "분말 대기", kinds=["manufacture"], limit=3)

    assert repository.calls == [{"query": "분말 대기", "limit": 3, "kinds": [KgmpKind.MANUFACTURE]}]
    assert result["status"] == "ok"
    [hit] = result["results"]
    assert hit["document"] == "의약품 제조 및 품질관리에 관한 규정"
    assert hit["location"] == "PDF 311쪽"
    assert hit["clause_path"] == ["[별표 17] 4.7 다."]
    assert len(hit["excerpt"]) == 400 and hit["excerpt"].endswith("…")
    assert hit["score"] == 0.877
    assert hit["evidence"] == {
        "kind": "document",
        "label": "의약품 제조 및 품질관리에 관한 규정",
        "ref": "KGMP-p311-s5",
        "location": "PDF 311쪽",
    }


async def test_search_regulation_without_vector_store_tells_llm_to_mark_unconfirmed() -> None:
    # 테스트에서는 lifespan이 돌지 않아 vector_database가 연결되지 않은 상태다.
    result = await search_regulation.ainvoke({"query": "분말 대기"})

    # 도구 실패는 [search_unavailable] 코드로 '결과 없음'과 구별된다
    assert parse_tool_error(result) == ("search_unavailable", UNAVAILABLE_MESSAGE)


async def test_search_regulation_docs_no_results_is_not_a_failure() -> None:
    repository = _FakeRepository(empty=True)

    result = await search_regulation_docs(repository, "관계없는 질문", score_threshold=0.8)

    assert repository.thresholds == [0.8]
    assert result == {
        "source": "kgmp",
        "status": "no_results",
        "results": [],
        "message": NO_RESULTS_MESSAGE,
    }


# ── 원인 논문 (capa_reason) ───────────────────────────────────────────────────


TITLE = "Moisture Behavior of Pharmaceutical Powder"


class _FakeReasonRepository:
    def __init__(self, *, empty: bool = False) -> None:
        self.calls: list[dict] = []
        self.empty = empty

    async def search_reason(self, query, *, limit, score_threshold=None):
        self.calls.append({"query": query, "limit": limit, "score_threshold": score_threshold})
        if self.empty:
            return []
        return [
            ReasonSearchHit(
                point_id=7,
                score=0.93412,
                chunk=ReasonChunk.model_validate(
                    {
                        "id": "REASON-Koumbogle-p3-2",
                        "kind": TITLE,
                        "document_id": "fe9bdcd6",
                        "location": "PDF 3쪽",
                        "heading": f"{TITLE} · Koumbogle, Gosselin",
                        "scope": f"{TITLE} · Koumbogle, Gosselin",
                        "source": "data/reason/koumbogle.pdf",
                        "text": "a" * 1000,
                        "warning": "",
                    }
                ),
            )
        ]


def test_reason_chunk_reads_title_and_authors_from_payload() -> None:
    chunk = ReasonChunk.model_validate(
        {"id": "c", "kind": "제목", "document_id": "d", "location": "PDF 1쪽", "text": "t"}
    )

    assert chunk.title == "제목"
    assert chunk.authors == ""  # heading이 없으면 저자 없음


async def test_search_literature_docs_formats_hits() -> None:
    repository = _FakeReasonRepository()

    result = await search_literature_docs(repository, "moisture", limit=3, score_threshold=0.9)

    assert repository.calls == [{"query": "moisture", "limit": 3, "score_threshold": 0.9}]
    assert (result["source"], result["status"]) == ("literature", "ok")
    [hit] = result["results"]
    assert hit["document"] == "Moisture Behavior of Pharmaceutical Powder"
    assert hit["authors"] == "Koumbogle, Gosselin"
    assert len(hit["excerpt"]) == 400 and hit["excerpt"].endswith("…")
    assert hit["score"] == 0.934
    assert hit["evidence"] == {
        "kind": "document",
        "label": "논문: Moisture Behavior of Pharmaceutical Powder (Koumbogle, Gosselin)",
        "ref": "REASON-Koumbogle-p3-2",
        "location": "PDF 3쪽",
    }


async def test_search_literature_docs_no_results_is_not_a_failure() -> None:
    result = await search_literature_docs(_FakeReasonRepository(empty=True), "unrelated")

    assert result == {
        "source": "literature",
        "status": "no_results",
        "results": [],
        "message": LITERATURE_NO_RESULTS_MESSAGE,
    }


async def test_search_literature_without_vector_store_is_tool_failure() -> None:
    result = await search_literature.ainvoke({"query": "moisture"})

    assert parse_tool_error(result) == ("search_unavailable", LITERATURE_UNAVAILABLE_MESSAGE)


# ── 사내 SOP (capa_sop) ───────────────────────────────────────────────────────


SOP_TITLE = "타정 수율 일탈 대응 표준작업절차서"


def _sop_chunk(
    chunk_id: str, location: str, text: str = "혼합분말은 밀폐 용기로 대기한다."
) -> SopChunk:
    return SopChunk.model_validate(
        {
            "id": chunk_id,
            "kind": SOP_TITLE,
            "source": "data/SOP/SOP.docx",
            "location": location,
            "heading": location.rsplit(" > ", 1)[-1],
            "scope": SOP_TITLE,
            "text": text,
            "warning": "",
        }
    )


class _FakeSopRepository:
    def __init__(self, *, empty: bool = False) -> None:
        self.calls: list[dict] = []
        self.empty = empty

    async def search_sop(self, query, *, limit, score_threshold=None):
        self.calls.append({"query": query, "limit": limit, "score_threshold": score_threshold})
        if self.empty:
            return []
        return [
            SopSearchHit(
                point_id=3,
                score=0.88123,
                chunk=_sop_chunk("SOP-SOP-4", "3. 작업 절차 > 3.2 분말 대기·투입", "가" * 1000),
            ),
            SopSearchHit(
                point_id=12,
                score=0.87,
                chunk=_sop_chunk("SOP-SOP-13", "4. 사례 1 — 제품 13 · 배치 851 > 4.3 CA·PA"),
            ),
        ]


def test_sop_chunk_tells_case_sections_apart() -> None:
    assert not _sop_chunk("a", "3. 작업 절차 > 3.6 CA·PA 작성 기준").is_case
    assert _sop_chunk("b", "5. 사례 2 — 제품 17 · 배치 717 (종결)").is_case


async def test_search_sop_docs_formats_hits() -> None:
    repository = _FakeSopRepository()

    result = await search_sop_docs(repository, "용기 개방", limit=2, score_threshold=0.8)

    assert repository.calls == [{"query": "용기 개방", "limit": 2, "score_threshold": 0.8}]
    assert (result["source"], result["status"]) == ("sop", "ok")
    procedure, case = result["results"]
    assert procedure["document"] == SOP_TITLE
    assert procedure["location"] == "3. 작업 절차 > 3.2 분말 대기·투입"
    assert procedure["heading"] == "3.2 분말 대기·투입"
    assert procedure["section"] == "절차"
    assert len(procedure["excerpt"]) == 400 and procedure["excerpt"].endswith("…")
    assert procedure["score"] == 0.881
    assert procedure["evidence"] == {
        "kind": "document",
        "label": SOP_TITLE,
        "ref": "SOP-SOP-4",
        "location": "3. 작업 절차 > 3.2 분말 대기·투입",
    }
    # 지난 일탈 사례는 절차와 구별된다 (CAPA는 참고 사례로만 인용)
    assert case["section"] == "사례"


async def test_search_sop_docs_no_results_is_not_a_failure() -> None:
    result = await search_sop_docs(_FakeSopRepository(empty=True), "관계없는 질문")

    assert result == {
        "source": "sop",
        "status": "no_results",
        "results": [],
        "message": SOP_NO_RESULTS_MESSAGE,
    }


async def test_search_sop_without_vector_store_is_tool_failure() -> None:
    result = await search_sop.ainvoke({"query": "용기 개방 시간"})

    assert parse_tool_error(result) == ("search_unavailable", SOP_UNAVAILABLE_MESSAGE)
