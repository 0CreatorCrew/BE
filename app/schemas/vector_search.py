from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class KgmpKind(StrEnum):
    """KGMP 컬렉션의 payload `kind` (keyword 인덱스, 필터용).

    값은 적재 데이터 그대로다 ("manifacture"는 저장값의 철자). 코드에서는 멤버 이름으로만 참조하고,
    적재 쪽에서 값을 바꾸면 여기 값만 고친다 (tests/vector의 facet 테스트가 어긋남을 잡는다).
    """

    MANUFACTURE = "manifacture"  # 의약품 제조 및 품질관리에 관한 규정 (GMP 고시)
    APPROVAL = "assign"  # 의약품의 품목허가·신고·심사 규정 (허가·심사 고시)


class ClauseContext(BaseModel):
    """청크가 속한 상위 조항(장·절 제목 등). 바깥쪽부터 순서대로."""

    id: str
    text: str
    location: str = ""
    warning: str = ""


class KgmpChunk(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    chunk_id: str = Field(alias="id", description="청크 ID (예: KGMP-p111-s4)")
    # 새 kind가 적재돼도 검색 전체가 검증 오류로 실패하지 않도록 enum이 아닌 str로 받는다.
    kind: str = Field(description="KgmpKind 값 (manifacture | assign)")
    document_id: str = Field(description="원본 문서 ID (적재 쪽 식별자)")
    location: str = Field(description="예: PDF 111쪽")
    heading: str = ""
    scope: str = ""
    text: str
    warning: str = ""
    clause_context: list[ClauseContext] = []


class KgmpSearchHit(BaseModel):
    point_id: int | str
    score: float
    chunk: KgmpChunk


REASON_HEADING_SEPARATOR = " · "
"""`heading` = "제목 · 저자". 저자는 이 구분자 뒤."""


class ReasonChunk(BaseModel):
    """수율 일탈 원인 논문(capa_reason) 청크. 본문은 영어다.

    payload의 `kind`에는 문서 종류가 아니라 **논문 제목**이 들어 있다 (KGMP와 다름).
    """

    model_config = ConfigDict(populate_by_name=True)

    chunk_id: str = Field(alias="id", description="청크 ID (예: REASON-<파일명>-p1-1)")
    title: str = Field(alias="kind", description="논문 제목")
    document_id: str = Field(description="원본 논문 ID (적재 쪽 식별자)")
    location: str = Field(description="예: PDF 3쪽")
    heading: str = Field(default="", description="제목 · 저자")
    source: str = Field(default="", description="원본 PDF 경로 (적재 쪽)")
    text: str
    warning: str = ""

    @property
    def authors(self) -> str:
        _, sep, authors = self.heading.partition(REASON_HEADING_SEPARATOR)
        return authors.strip() if sep else ""


class ReasonSearchHit(BaseModel):
    point_id: int | str
    score: float
    chunk: ReasonChunk


SOP_CASE_MARKER = "사례"
"""SOP `location`에 이 말이 있으면 지난 일탈의 사례 구역(4·5장)이다. 절차가 아니라 참고 사례."""


class SopChunk(BaseModel):
    """사내 SOP(capa_sop) 청크.

    payload의 `kind`에는 **SOP 제목**이 들어 있다 (논문 컬렉션과 같은 방식). `location`은 절 경로
    (예: "3. 작업 절차 > 3.6 CA·PA 작성 기준"). `document_id`는 없다.
    """

    model_config = ConfigDict(populate_by_name=True)

    chunk_id: str = Field(alias="id", description="청크 ID (예: SOP-SOP-8)")
    title: str = Field(alias="kind", description="SOP 제목")
    location: str = Field(description="절 경로")
    heading: str = ""
    scope: str = ""
    source: str = Field(default="", description="원본 문서 경로 (적재 쪽)")
    text: str
    warning: str = ""

    @property
    def is_case(self) -> bool:
        """지난 일탈 사례 구역인가 (절차·기준이 아님)."""
        return SOP_CASE_MARKER in self.location


class SopSearchHit(BaseModel):
    point_id: int | str
    score: float
    chunk: SopChunk
