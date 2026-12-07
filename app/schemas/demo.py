"""라이브 시연 DTO."""

from decimal import Decimal

from pydantic import BaseModel, Field


class DemoBatchLoaded(BaseModel):
    """적재한 시연 배치."""

    batch_no: str
    order_id: int
    process_name: str = Field(description="수율이 기록된 공정 (타정)")
    yield_pct: Decimal = Field(description="공정 수율(%)")
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None
