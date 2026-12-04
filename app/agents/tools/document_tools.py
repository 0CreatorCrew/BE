"""규정 문서 검색 툴 (KGMP). CAPA '문서 근거', RCA 조사 근거에 쓴다.

- agents가 쓸 수 있는 유일한 repository인 `vector_search_repository`를 통해 검색한다 (읽기 전용).
- 결과는 화면 칸과 같은 이름: 검색 문서 / 문서 위치 / 원문 발췌 + 원문 보기용 chunk_id.
- 벡터 저장소가 없거나 장애면 `ToolException` — LLM이 그 칸을 '확인 필요'로 남기도록 안내한다.
- SOP·제조지시서 문서는 아직 적재되지 않았다. 컬렉션이 생기면 `source` 인자를 추가한다.
"""

import json
from typing import Annotated, Any, Literal

from langchain_core.tools import ToolException, tool
from pydantic import Field

from app.core.config import get_settings
from app.core.exceptions import VectorStoreNotConfiguredError, VectorStoreUnavailableError
from app.repositories.vector_search_repository import (
    VectorSearchRepository,
    get_vector_search_repository,
)
from app.schemas.investigation import EvidenceRef
from app.schemas.vector_search import KgmpKind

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
UNAVAILABLE_MESSAGE = (
    "규정 검색을 할 수 없습니다 (벡터 저장소 미설정 또는 일시 장애). "
    "문서 근거 칸은 '확인 필요'로 남기세요."
)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def search_regulation_docs(
    repository: VectorSearchRepository,
    query: str,
    *,
    kinds: list[KgmpKindName] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    hits = await repository.search_kgmp(
        query, limit=limit, kinds=[_KIND_BY_NAME[k] for k in kinds] if kinds else None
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
    return {"source": "kgmp", "results": results}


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
    문서 근거로 쓰고, 인용할 때는 chunk_id를 함께 남긴다. 제조지시서·SOP는 검색되지 않는다."""
    try:
        repository = get_vector_search_repository(get_settings())
        result = await search_regulation_docs(repository, query, kinds=kinds, limit=limit)
    except (VectorStoreNotConfiguredError, VectorStoreUnavailableError) as exc:
        raise ToolException(UNAVAILABLE_MESSAGE) from exc
    return json.dumps(result, ensure_ascii=False)


search_regulation.handle_tool_error = True
