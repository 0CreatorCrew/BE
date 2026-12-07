"""수율 대시보드 상단 그래프 DTO: 제품 코드별 운영 중인 캠페인과 배치별 타정 수율."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import CustomModel

type BatchState = Literal["조치 필요", "종결", "정상", "현재 공정", "예정"]


class CampaignBatch(CustomModel):
    """그래프의 점 하나."""

    order_id: int
    batch_no: str
    process_name: str | None = Field(description="수율을 보는 공정 (타정). 제조지시에 없으면 null")
    work_start: datetime | None
    work_end: datetime | None
    yield_pct: Decimal | None = Field(description="실제 수율(%). 기록 전이면 null (0이 아님)")
    yield_lower_limit: Decimal | None = Field(description="이 배치의 제조지시에 적용된 하한(%)")
    yield_upper_limit: Decimal | None = Field(description="상한(%). 기준이 없으면 null")
    state: BatchState = Field(
        description=(
            "조치 필요: 완료되지 않은 사건이 있거나, 상하한을 벗어났는데 사건이 없음. "
            "종결: 사건이 모두 완료. 정상: 상하한 이내. 현재 공정: 시작했고 수율 기록 전. "
            "예정: 시작 전"
        )
    )
    incident_id: int | None = Field(
        description="이 배치의 사건 (완료되지 않은 것 먼저, 그다음 최신). 없으면 null"
    )


class ActiveCampaign(CustomModel):
    """그래프 카드 하나."""

    campaign_id: int
    campaign_no: str
    status: str = Field(description="운영 중")
    started_at: datetime | None = Field(
        description="첫 배치의 작업 시작. 아직 시작한 배치가 없으면 null"
    )
    yield_lower_limit: Decimal | None = Field(
        description="하한선(%). 배치마다 다르면 가장 최근에 시작한 배치의 기준"
    )
    yield_upper_limit: Decimal | None = Field(description="상한선(%). 기준이 없으면 null")
    batch_count: int = Field(description="전체 배치 수 (예정 포함)")
    measured_count: int = Field(description="수율이 기록된 배치 수 ('하한 아래 1 / 2'의 2)")
    below_limit_count: int = Field(description="하한보다 낮은 배치 수 ('하한 아래 1 / 2'의 1)")
    needs_action: bool = Field(description="조치 필요 배치가 하나라도 있는지")
    batches: list[CampaignBatch] = Field(description="작업 시작순. 시작 전 배치는 뒤에")


class ActiveCampaignResponse(BaseModel):
    product_code: str
    product_name: str
    campaigns: list[ActiveCampaign] = Field(description="운영 중인 캠페인. 없으면 빈 목록")
