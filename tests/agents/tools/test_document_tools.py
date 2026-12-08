"""규정·논문 검색 툴. 결과 변환은 가짜 repository로, 미설정 시 동작은 실제 홀더로 확인
(네트워크 없음).

실제 Qdrant 검색은 tests/vector/test_regulation_tool.py·test_reason_search.py.
"""

import pytest

from app.agents.tools import parse_tool_error, search_literature, search_regulation
from app.agents.tools.document_tools import (
    LITERATURE_NO_RESULTS_MESSAGE,
    LITERATURE_UNAVAILABLE_MESSAGE,
    NO_RESULTS_MESSAGE,
    UNAVAILABLE_MESSAGE,
    search_literature_docs,
    search_regulation_docs,
)
from app.schemas.vector_search import (
    ClauseContext,
    KgmpChunk,
    KgmpKind,
    KgmpSearchHit,
    ReasonChunk,
    ReasonSearchHit,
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
