"""RCA·CAPA 에이전트가 공용으로 쓰는 사건 단위 분석 컨텍스트와 근거·진행 단계 DTO.

- `InvestigationContext`: 서비스가 DB에서 미리 만들어 그래프 입력 state에 넣는 데이터.
  에이전트 툴(`app.agents.tools`)은 이것을 `InjectedState`로 읽기만 한다
  (LLM이 숫자 배열을 넘기지 않음).
- 에이전트 그래프 state(가설, 6M 칸, 현재 단계 등)는 에이전트마다 정의한다. 여기에는 두지 않는다.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

from app.schemas.base import CustomModel
from app.schemas.stats import FeatureTable

# DB CHECK 값과 같다 (rca_data_source.category_6m / rca_hypothesis.category_6m / source_system).
type Category6M = Literal["자재", "설비", "방법", "측정", "인력", "환경"]
type SourceSystem = Literal["MES", "LIMS", "QMS", "설비 이력", "기타"]


class VariableInfo(BaseModel):
    """FeatureTable 열 하나의 표시 정보.

    툴 결과와 화면(영향을 준 인자, 근거 자료 탭)에 그대로 쓴다.
    """

    name: str = Field(description="FeatureTable 열 이름 (예: setup_duration_min)")
    label: str = Field(description="화면 이름 (예: 셋업 시간)")
    unit: str | None = Field(default=None, description="단위 (예: 분, N, %)")
    category_6m: Category6M | None = Field(default=None, description="6M 범주. 결과 변수는 null")
    source_system: SourceSystem = Field(description="조사 시스템 (rca_data_source.source_system)")
    role: Literal["factor", "outcome"] = Field(
        default="factor", description="factor: 원인 후보 변수, outcome: 결과 변수(수율)"
    )


class FocusBatch(BaseModel):
    """조사 대상 배치 (발생보고서의 배치·공정). 화면 3·10 배치 카드의 값.

    발생보고서 없이 배치 번호로 만든 컨텍스트(물어보기)는 incident 필드가 null이다.
    """

    incident_id: int | None = None
    incident_no: str | None = None
    incident_type: str | None = Field(default=None, description="수율 이상 | 수율 일탈")
    department: str | None = Field(default=None, description="발생보고서의 관할 부서")
    order_id: int
    batch_no: str
    product_id: int
    product_code: str
    product_name: str
    step_no: int
    process_id: int
    process_name: str
    equipment_name: str | None = None
    work_start: datetime | None = None
    work_end: datetime | None = None
    yield_pct: Decimal | None = Field(default=None, description="이 배치·공정의 측정 수율(%)")
    yield_lower_limit: Decimal = Field(
        description="하한(%). 발생보고서는 보고 시점 스냅샷, 배치 번호 컨텍스트는 제조지시 하한"
    )
    shortfall_pct: Decimal | None = Field(
        default=None, description="하한 - 수율 (%p). 하한 이상이면 0, 수율이 없으면 null"
    )
    batch_size: Decimal
    batch_size_unit: str
    chipped_pct: Decimal | None = Field(
        default=None, description="깨짐 수량 / 투입 (%). 깨짐 기록이 없으면 null"
    )
    material_lots: list[str] = Field(default=[], description="주성분 로트 번호")


class ComparisonScope(BaseModel):
    """비교 범위.

    "자료 모으기, 비교 130배치" 같은 문구와 조사 보고서 '조사 기간 및 비교 범위'에 쓴다.
    """

    product_code: str
    process_name: str
    n_reference_batches: int = Field(description="focus 배치를 뺀 비교 배치 수")
    batch_nos: list[str] = Field(description="표에 들어간 배치 번호 (row_ids와 같은 순서)")


class BatchFacts(BaseModel):
    """배치 한 개의 숫자가 아닌 기록 (FeatureTable에 못 넣는 값). 5 Why·유사 사례 근거에 쓴다."""

    batch_no: str
    work_start: datetime | None = None
    work_end: datetime | None = None
    equipment: list[str] = Field(default=[], description="그 공정에서 쓴 설비 이름")
    material_lots: list[str] = Field(default=[], description="주성분 로트 번호")
    yield_out_reason: str | None = Field(default=None, description="수율관리기준 이탈 사유")
    stop_reason: str | None = Field(default=None, description="정지 사유. null = 기록 없음")
    startup_waste_source: str | None = Field(default=None, description="셋업 폐기 수량의 출처")


class InvestigationContext(BaseModel):
    focus: FocusBatch
    table: FeatureTable = Field(description="row_ids = 배치 번호, focus_row_ids = 조사 대상 배치")
    variables: dict[str, VariableInfo] = Field(description="열 이름 → 표시 정보 (표의 모든 열)")
    outcome: str = Field(default="yield_pct", description="결과 변수 열 이름")
    scope: ComparisonScope
    records: dict[str, BatchFacts] = Field(
        default={}, description="배치 번호 → 숫자가 아닌 기록 (표의 배치만)"
    )
    missing_batch_nos: list[str] = Field(
        default=[], description="요청했지만 DB에 없는 배치 번호 (존재하지 않는 배치)"
    )
    excluded_batches: dict[str, str] = Field(
        default={},
        description="DB에는 있지만 표 범위 밖인 배치 번호 → 사유 (다른 제품, 공정 기록 없음 등)",
    )

    @model_validator(mode="after")
    def _check_variables(self) -> Self:
        missing = set(self.table.features) - set(self.variables)
        if missing:
            raise ValueError(f"variables missing for features: {sorted(missing)}")
        unknown = set(self.variables) - set(self.table.features)
        if unknown:
            raise ValueError(f"variables not in table: {sorted(unknown)}")
        if self.outcome not in self.table.features:
            raise ValueError(f"outcome '{self.outcome}' not in table")
        unknown_batches = set(self.records) - set(self.table.row_ids)
        if unknown_batches:
            raise ValueError(f"records for batches not in table: {sorted(unknown_batches)}")
        return self

    def factor_names(self) -> list[str]:
        """결과 변수를 뺀 원인 후보 변수 (표 열 순서)."""
        return [
            name
            for name in self.table.features
            if name != self.outcome and self.variables[name].role == "factor"
        ]


class BatchContextSet(BaseModel):
    """여러 제품·공정의 배치를 함께 다룰 때 (물어보기). 그룹(제품 × 공정)마다 컨텍스트 하나.

    각 컨텍스트의 `missing_batch_nos`·`excluded_batches`에도 같은 값이 들어 있어
    어느 컨텍스트로 조회해도 없는 배치·범위 밖 배치를 구별해 알린다.
    """

    contexts: list[InvestigationContext] = []
    missing_batch_nos: list[str] = Field(default=[], description="DB에 없는 배치 번호")
    excluded_batches: dict[str, str] = Field(
        default={}, description="DB에는 있지만 다루지 못하는 배치 → 사유"
    )

    def context_of(self, batch_no: str) -> InvestigationContext | None:
        """그 배치를 대상(focus 행)으로 둔 컨텍스트, 없으면 표에 그 배치가 있는 첫 컨텍스트."""
        for ctx in self.contexts:
            if batch_no in ctx.table.focus_row_ids:
                return ctx
        for ctx in self.contexts:
            if batch_no in ctx.table.row_ids:
                return ctx
        return None


class EvidenceRef(BaseModel):
    """근거 출처. 물어보기의 '출처', CAPA '문서 근거', 보고서 칸 출처가 같은 형식을 쓴다."""

    kind: Literal["db", "document"]
    label: str = Field(description="사람이 읽는 이름 (예: 배치 기록, KGMP 제조 고시)")
    ref: str = Field(description="db: 배치번호·변수명, document: 청크 ID")
    location: str | None = Field(default=None, description="문서 위치 (예: PDF 311쪽)")


class AgentStep(CustomModel):
    """에이전트가 한 일 한 줄. rca_agent_run.steps 원소와 같은 모양."""

    stage: int = Field(ge=0, description="단계 번호 (화면 '지금 단계 번호')")
    text: str = Field(description="화면에 보이는 한 줄 (예: 자료 모으기, 비교 130배치)")
    at: datetime
    data: dict[str, Any] = Field(default={}, description="화면 갱신용 구조화 값 (6M 칸 상태 등)")
