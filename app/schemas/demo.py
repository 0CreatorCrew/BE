"""라이브 시연 DTO."""

from decimal import Decimal

from pydantic import BaseModel, Field

from app.schemas.incident import YieldJudgment


class DemoBatchLoaded(BaseModel):
    """적재한 시연 배치."""

    batch_no: str
    order_id: int
    process_name: str = Field(description="수율이 기록된 공정 (타정)")
    yield_pct: Decimal = Field(description="공정 수율(%)")
    yield_lower_limit: Decimal
    yield_upper_limit: Decimal | None
    judgment: YieldJudgment = Field(description="하한 미달·상한 초과면 수율 일탈")
    incident_id: int | None = Field(
        description="자동 작성한 발생보고서 초안의 사건 ID. 범위 내면 null"
    )
    notified: list[int] = Field(description="수율 일탈 알림을 받은 사람 (people.person_id)")


class DemoBatchDeleted(BaseModel):
    """삭제한 시연 배치."""

    batch_nos: list[str] = Field(description="삭제한 배치. 851을 지우면 852도 함께 지운다")
    deleted: dict[str, int] = Field(description="표 이름 → 지운 행 수")
