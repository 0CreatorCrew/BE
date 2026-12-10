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


class DemoActionsPerformed(BaseModel):
    """수행한 것으로 기록한 CAPA 조치 (사건 하나의 CA·PA 전부)."""

    incident_id: int
    batch_no: str
    actions: list[str] = Field(description="이번에 완료로 기록한 조치 ID (CA-R1-01, PA-R1-01 …)")
    loaded_batch: DemoBatchLoaded | None = Field(
        description="조치 후 배치로 이번에 적재한 시연 배치 (851 사건이면 852). "
        "이미 적재돼 있었거나 다음 시연 배치가 없으면 null"
    )
    evaluation_started: bool = Field(
        description="CAPA Agent가 유효성 평가 초안을 쓰기 시작했는지. 끝나면 공정 엔지니어·"
        "품질 담당자에게 알림이 간다"
    )
