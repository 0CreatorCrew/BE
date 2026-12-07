"""수율 대시보드 배치 카드 DTO: 공정 진행 상태, 지금 볼 공정의 수율·양품 수, 같은 로트 평균 비교."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel
from app.schemas.incident import YieldJudgment

type StepState = Literal["완료", "진행 중", "수행 전"]


class BatchIncident(BaseModel):
    """카드 제목 옆 배지와 발생보고서 버튼이 가리키는 사건."""

    incident_id: int
    incident_no: str
    incident_type: str = Field(description="수율 이상 | 수율 일탈")
    type_label: str = Field(description="화면 이름 (수율 이상 → 이상 추세)")
    status: str


class BatchStep(CustomModel):
    """공정 단계 한 칸."""

    step_no: int
    process_name: str
    state: StepState = Field(
        description="진행 중: 끝나지 않았거나, 이 공정에 완료되지 않은 사건이 있음"
    )
    on_hold: bool = Field(description="앞 공정의 사건 때문에 시작하지 못함 (화면의 '보류')")
    is_current: bool = Field(description="`current`가 보여 주는 공정")
    work_start: datetime | None
    work_end: datetime | None
    yield_pct: Decimal | None
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None
    judgment: YieldJudgment


class CurrentStep(CustomModel):
    """지금 볼 공정의 수율과 배치 정보."""

    step_no: int
    process_name: str
    yield_pct: Decimal | None = Field(description="실제 수율(%). 기록 전이면 null (0이 아님)")
    yield_lower_limit: Decimal = Field(description="이 배치의 제조지시에 적용된 하한(%)")
    yield_upper_limit: Decimal | None = Field(description="상한(%). 기준이 없으면 null")
    judgment: YieldJudgment
    shortfall_pct: Decimal | None = Field(
        description="하한 − 수율(%p). 하한 미달일 때만, 아니면 null"
    )
    excess_pct: Decimal | None = Field(description="수율 − 상한(%p). 상한 초과일 때만, 아니면 null")
    min_good_qty: float | None = Field(
        description="최소 양품 수 = 수율 분모 × 하한. 분모가 없으면 null"
    )
    good_qty: float | None = Field(description="실제 양품 수. 기록이 없으면 null")
    short_qty: float | None = Field(
        description="부족한 양품 수. 부족하지 않으면 0, 계산할 수 없으면 null"
    )
    qty_unit: str | None = Field(description="양품 수의 단위 (예: 정)")
    equipment: list[str]
    material_lots: list[str] = Field(description="원료 번호 = 주성분 로트")
    work_start: datetime | None
    work_end: datetime | None


class LotComparisonRow(BaseModel):
    variable: str
    label: str = Field(description="예: 타정 수율, 최대 배출력")
    unit: str | None
    value: float | None = Field(description="이번 배치 값. 기록이 없으면 null")
    average: float | None = Field(description="같은 로트 배치들의 평균. 기록이 없으면 null")
    diff: float | None = Field(description="이번 − 평균. 둘 중 하나라도 없으면 null")
    n_used: int = Field(description="평균에 쓴 배치 수 (기록이 없는 배치는 뺀다)")


class LotComparison(BaseModel):
    """같은 주성분 로트를 쓴 다른 배치들의 평균과 비교."""

    material_lots: list[str]
    batch_nos: list[str] = Field(
        description="평균에 들어간 배치 (이번 배치 제외, 같은 제품·공정, 작업 시작순)"
    )
    rows: list[LotComparisonRow] = Field(
        description="기록이 있는 항목만. 비교할 배치가 없으면 빈 목록"
    )


class BatchCardResponse(BaseModel):
    order_id: int
    batch_no: str
    product_code: str
    product_name: str
    incident: BatchIncident | None = Field(
        description="이 배치의 사건 (완료되지 않은 것 먼저, 그다음 최신). 없으면 null"
    )
    steps: list[BatchStep] = Field(description="공정 순서대로")
    current: CurrentStep | None = Field(
        description=(
            "지금 볼 공정: 열린 사건의 공정 → 진행 중인 공정 → 수율이 기록된 마지막 공정 → "
            "끝난 마지막 공정. 시작 전 배치는 null"
        )
    )
    lot_comparison: LotComparison | None = Field(description="`current`가 없으면 null")
