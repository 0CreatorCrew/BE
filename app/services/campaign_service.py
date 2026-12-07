"""수율 대시보드 상단 그래프: 제품 코드별 운영 중인 캠페인과 배치별 타정 수율."""

from collections.abc import Mapping, Sequence
from itertools import groupby
from typing import Any

from app.core.exceptions import ProductCodeNotFoundError
from app.models.master import CAMPAIGN_ACTIVE
from app.repositories.campaign_repository import CampaignRepository
from app.schemas.campaign import (
    ActiveCampaign,
    ActiveCampaignResponse,
    BatchState,
    CampaignBatch,
)
from app.services.report_workflow import CLOSED

YIELD_PROCESS = "타정"
"""그래프가 보여 주는 수율의 공정."""


def _below(row: Mapping[str, Any]) -> bool:
    value, lower = row["yield_pct"], row["yield_lower_limit"]
    return value is not None and lower is not None and value < lower


def _above(row: Mapping[str, Any]) -> bool:
    value, upper = row["yield_pct"], row["yield_upper_limit"]
    return value is not None and upper is not None and value > upper


def batch_state(row: Mapping[str, Any]) -> BatchState:
    """그래프 범례의 상태. 사건이 수율보다 우선한다 (종결된 배치도 수율은 하한 아래다)."""
    if row["incident_status"] is not None:
        return "종결" if row["incident_status"] == CLOSED else "조치 필요"
    if row["yield_pct"] is not None:
        return "조치 필요" if _below(row) or _above(row) else "정상"
    return "예정" if row["work_start"] is None else "현재 공정"


class CampaignService:
    def __init__(self, repository: CampaignRepository) -> None:
        self._repository = repository

    async def list_active(self, product_code: str) -> ActiveCampaignResponse:
        product = await self._repository.get_product(product_code)
        if product is None:
            raise ProductCodeNotFoundError(product_code)
        rows = await self._repository.list_batches(
            product_id=product.product_id,
            campaign_status=CAMPAIGN_ACTIVE,
            process_name=YIELD_PROCESS,
            closed_status=CLOSED,
        )
        return ActiveCampaignResponse(
            product_code=product.product_code,
            product_name=product.product_name,
            campaigns=[
                _campaign(list(group)) for _, group in groupby(rows, lambda r: r["campaign_id"])
            ],
        )


def _campaign(rows: Sequence[Mapping[str, Any]]) -> ActiveCampaign:
    """캠페인 하나. `rows`는 작업 시작순(시작 전 배치는 뒤)이고 비어 있지 않다."""
    batches = [CampaignBatch(**row, state=batch_state(row)) for row in rows]
    started = [b for b in batches if b.work_start is not None]
    with_limit = [b for b in started or batches if b.yield_lower_limit is not None]
    latest = with_limit[-1] if with_limit else None
    return ActiveCampaign(
        campaign_id=rows[0]["campaign_id"],
        campaign_no=rows[0]["campaign_no"],
        status=rows[0]["campaign_status"],
        started_at=started[0].work_start if started else None,
        yield_lower_limit=latest.yield_lower_limit if latest else None,
        yield_upper_limit=latest.yield_upper_limit if latest else None,
        batch_count=len(batches),
        measured_count=sum(b.yield_pct is not None for b in batches),
        below_limit_count=sum(_below(row) for row in rows),
        needs_action=any(b.state == "조치 필요" for b in batches),
        batches=batches,
    )
