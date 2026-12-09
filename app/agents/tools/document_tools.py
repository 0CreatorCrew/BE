"""문서 검색 툴. KGMP 고시(`search_regulation`), 수율 일탈 원인 논문(`search_literature`),
사내 SOP(`search_sop`).

`search_regulation`은 CAPA '문서 근거', RCA·Chat 조사 근거에 쓴다.
`search_literature`는 RCA 5 Why의 메커니즘 근거 전용이다.
논문은 일반 지식이라 이 배치의 사실이 아니다 (RCA는 논문만으로 Why를 `확인`하지 않는다).
`search_sop`은 CAPA(CA·PA 작성 기준, 작업 절차)와 Chat(사내 절차 질문)에 쓴다.
SOP의 '사례' 구역(지난 일탈의 원인·CA·PA)은 `section: "사례"`로 구별한다 — 절차가 아니라 참고 사례.

- agents가 쓸 수 있는 유일한 repository인 `vector_search_repository`를 통해 검색한다 (읽기 전용).
- 결과는 화면 칸과 같은 이름: 검색 문서 / 문서 위치 / 원문 발췌 + 원문 보기용 chunk_id.
- 벡터 저장소가 없거나 장애면 `ToolException("[search_unavailable] …")` — 도구 실패.
  LLM이 그 칸을 '확인 필요'로 남기도록 안내한다.
- 검색은 됐지만 맞는 조항이 없으면 `status: "no_results"` — 도구 실패와 구별한다.
  `KGMP_SEARCH_MIN_SCORE`를 주면 그보다 낮은 점수의 결과는 버린다.
- 제조지시서 문서는 아직 적재되지 않았다.
- 세 툴은 같은 결과 형식(document·location·excerpt·chunk_id·evidence)과 오류 규약을 쓴다.
  `source`(`kgmp` | `literature` | `sop`)로 구별한다.
"""

import json
from typing import Annotated, Any, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from app.agents.tools._tooling import format_tool_error
from app.core.config import get_settings
from app.core.exceptions import VectorStoreNotConfiguredError, VectorStoreUnavailableError
from app.repositories.vector_search_repository import (
    VectorSearchRepository,
    get_vector_search_repository,
)
from app.schemas.investigation import EvidenceRef
from app.schemas.vector_search import KgmpKind, ReasonSearchHit

EXCERPT_CHARS = 400
CLAUSE_CHARS = 80

type KgmpKindName = Literal["manufacture", "approval"]

_KIND_BY_NAME: dict[str, KgmpKind] = {
    "manufacture": KgmpKind.MANUFACTURE,
    "approval": KgmpKind.APPROVAL,
}
DOCUMENT_TITLES: dict[str, str] = {
    KgmpKind.MANUFACTURE.value: "의약품 제조 및 품질관리에 관한 규정",
    KgmpKind.APPROVAL.value: "의약품의 품목허가·신고·심사 규정",
}
UNAVAILABLE_CODE = "search_unavailable"
UNAVAILABLE_MESSAGE = (
    "규정 검색을 할 수 없습니다 (벡터 저장소 미설정 또는 일시 장애). "
    "문서 근거 칸은 '확인 필요'로 남기세요."
)
NO_RESULTS_MESSAGE = (
    "검색어와 맞는 규정 조항을 찾지 못했습니다. 문헌 근거가 없다고 답하고 추측하지 마세요."
)
LITERATURE_UNAVAILABLE_MESSAGE = (
    "논문 검색을 할 수 없습니다 (벡터 저장소 미설정 또는 일시 장애). "
    "문헌 근거 없이 데이터 툴로 조사를 계속하세요."
)
LITERATURE_NO_RESULTS_MESSAGE = (
    "검색어와 맞는 논문 구절을 찾지 못했습니다. "
    "영어 키워드로 다시 찾거나, 문헌 근거 없이 진행하세요."
)
SOP_UNAVAILABLE_MESSAGE = (
    "SOP 검색을 할 수 없습니다 (벡터 저장소 미설정 또는 일시 장애). "
    "SOP 근거 없이 쓰고 그 한계를 밝히세요."
)
SOP_NO_RESULTS_MESSAGE = (
    "검색어와 맞는 SOP 절을 찾지 못했습니다. 다른 표현으로 찾거나, SOP 근거 없이 진행하세요."
)
SECTION_PROCEDURE = "절차"
SECTION_CASE = "사례"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def search_regulation_docs(
    repository: VectorSearchRepository,
    query: str,
    *,
    kinds: list[KgmpKindName] | None = None,
    limit: int = 5,
    score_threshold: float | None = None,
) -> dict[str, Any]:
    hits = await repository.search_kgmp(
        query,
        limit=limit,
        kinds=[_KIND_BY_NAME[k] for k in kinds] if kinds else None,
        score_threshold=score_threshold,
    )
    results = []
    for hit in hits:
        chunk = hit.chunk
        title = DOCUMENT_TITLES.get(chunk.kind, chunk.kind)
        results.append(
            {
                "document": title,
                "heading": chunk.heading,
                "location": chunk.location,
                "clause_path": [_clip(c.text, CLAUSE_CHARS) for c in chunk.clause_context],
                "excerpt": _clip(chunk.text, EXCERPT_CHARS),
                "score": round(hit.score, 3),
                "chunk_id": chunk.chunk_id,
                "warning": chunk.warning or None,
                "evidence": EvidenceRef(
                    kind="document", label=title, ref=chunk.chunk_id, location=chunk.location
                ).model_dump(),
            }
        )
    if not results:
        return {
            "source": "kgmp",
            "status": "no_results",
            "results": [],
            "message": NO_RESULTS_MESSAGE,
        }
    return {"source": "kgmp", "status": "ok", "results": results}


@tool
async def search_regulation(
    query: Annotated[str, Field(min_length=1, description="찾을 내용 (예: 분말 대기 시간 관리)")],
    kinds: Annotated[
        list[KgmpKindName] | None,
        Field(
            description="manufacture: 의약품 제조 및 품질관리에 관한 규정(GMP), "
            "approval: 품목허가·신고·심사 규정. 생략하면 둘 다"
        ),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=10, description="결과 수")] = 5,
) -> str:
    """KGMP 고시 원문에서 조치·근거와 관련된 조항을 찾는다. 결과의 document·location·excerpt를
    문서 근거로 쓰고, 인용할 때는 chunk_id를 함께 남긴다. 사내 SOP는 search_sop으로 찾는다."""
    settings = get_settings()
    try:
        repository = get_vector_search_repository(settings)
        result = await search_regulation_docs(
            repository,
            query,
            kinds=kinds,
            limit=limit,
            score_threshold=settings.KGMP_SEARCH_MIN_SCORE,
        )
    except (VectorStoreNotConfiguredError, VectorStoreUnavailableError) as exc:
        raise ToolException(format_tool_error(UNAVAILABLE_CODE, UNAVAILABLE_MESSAGE)) from exc
    return json.dumps(result, ensure_ascii=False)


search_regulation.handle_tool_error = True


def _literature_label(hit: ReasonSearchHit) -> str:
    authors = hit.chunk.authors
    return f"논문: {hit.chunk.title}" + (f" ({authors})" if authors else "")


async def search_literature_docs(
    repository: VectorSearchRepository,
    query: str,
    *,
    limit: int = 5,
    score_threshold: float | None = None,
) -> dict[str, Any]:
    hits = await repository.search_reason(query, limit=limit, score_threshold=score_threshold)
    results = []
    for hit in hits:
        chunk = hit.chunk
        label = _literature_label(hit)
        results.append(
            {
                "document": chunk.title,
                "authors": chunk.authors or None,
                "location": chunk.location,
                "excerpt": _clip(chunk.text, EXCERPT_CHARS),
                "score": round(hit.score, 3),
                "chunk_id": chunk.chunk_id,
                "warning": chunk.warning or None,
                "evidence": EvidenceRef(
                    kind="document", label=label, ref=chunk.chunk_id, location=chunk.location
                ).model_dump(),
            }
        )
    if not results:
        return {
            "source": "literature",
            "status": "no_results",
            "results": [],
            "message": LITERATURE_NO_RESULTS_MESSAGE,
        }
    return {"source": "literature", "status": "ok", "results": results}


@tool
async def search_literature(
    query: Annotated[
        str,
        Field(
            min_length=1,
            description="찾을 메커니즘. 논문이 영어라 영어 키워드가 잘 찾힌다 "
            "(예: moisture content of powder during tableting)",
        ),
    ],
    limit: Annotated[int, Field(ge=1, le=10, description="결과 수")] = 5,
) -> str:
    """수율 일탈 원인을 다룬 논문(영어, 습도·수분·부형제와 타정·정제 물성)에서 메커니즘을 찾는다.
    "왜 그 변수가 수율에 영향을 주나"의 일반 근거일 뿐 이 배치에서 일어난 사실이 아니다 — 이 배치의
    사실은 데이터 툴로 확인한다. 인용할 때는 chunk_id를 함께 남긴다."""
    settings = get_settings()
    try:
        repository = get_vector_search_repository(settings)
        result = await search_literature_docs(
            repository, query, limit=limit, score_threshold=settings.REASON_SEARCH_MIN_SCORE
        )
    except (VectorStoreNotConfiguredError, VectorStoreUnavailableError) as exc:
        raise ToolException(
            format_tool_error(UNAVAILABLE_CODE, LITERATURE_UNAVAILABLE_MESSAGE)
        ) from exc
    return json.dumps(result, ensure_ascii=False)


search_literature.handle_tool_error = True


async def search_sop_docs(
    repository: VectorSearchRepository,
    query: str,
    *,
    limit: int = 5,
    score_threshold: float | None = None,
) -> dict[str, Any]:
    hits = await repository.search_sop(query, limit=limit, score_threshold=score_threshold)
    results = []
    for hit in hits:
        chunk = hit.chunk
        results.append(
            {
                "document": chunk.title,
                "heading": chunk.heading,
                "location": chunk.location,
                "section": SECTION_CASE if chunk.is_case else SECTION_PROCEDURE,
                "excerpt": _clip(chunk.text, EXCERPT_CHARS),
                "score": round(hit.score, 3),
                "chunk_id": chunk.chunk_id,
                "warning": chunk.warning or None,
                "evidence": EvidenceRef(
                    kind="document", label=chunk.title, ref=chunk.chunk_id, location=chunk.location
                ).model_dump(),
            }
        )
    if not results:
        return {
            "source": "sop",
            "status": "no_results",
            "results": [],
            "message": SOP_NO_RESULTS_MESSAGE,
        }
    return {"source": "sop", "status": "ok", "results": results}


@tool
async def search_sop(
    query: Annotated[
        str, Field(min_length=1, description="찾을 내용 (예: 분말 용기 개방 시간 기준)")
    ],
    limit: Annotated[int, Field(ge=1, le=10, description="결과 수")] = 5,
) -> str:
    """사내 SOP(타정 수율 일탈 대응 표준작업절차서)에서 작업 절차·기준, 원인별 CA·PA 작성 기준 표,
    유효성 판정 규칙을 찾는다. section이 "사례"인 결과는 지난 일탈의 사례라 이번 배치의 사실이
    아니다 — 형식 참고로만 쓴다. 인용할 때는 chunk_id를 함께 남긴다."""
    settings = get_settings()
    try:
        repository = get_vector_search_repository(settings)
        result = await search_sop_docs(
            repository, query, limit=limit, score_threshold=settings.SOP_SEARCH_MIN_SCORE
        )
    except (VectorStoreNotConfiguredError, VectorStoreUnavailableError) as exc:
        raise ToolException(format_tool_error(UNAVAILABLE_CODE, SOP_UNAVAILABLE_MESSAGE)) from exc
    return json.dumps(result, ensure_ascii=False)


search_sop.handle_tool_error = True
