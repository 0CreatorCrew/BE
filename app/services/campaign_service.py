"""수율 대시보드 그래프: 제품 코드별 캠페인(운영 중 / 과거 이력)과 배치별 타정 수율."""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any

from app.core.exceptions import CampaignInputError, ProductCodeNotFoundError
from app.models.master import CAMPAIGN_ACTIVE, CAMPAIGN_CLOSED, Product
from app.repositories.campaign_repository import CampaignRepository
from app.schemas.campaign import (
    ActiveCampaign,
    ActiveCampaignResponse,
    BatchState,
    CampaignBatch,
    CampaignHistoryResponse,
    HistoryBatch,
    HistoryCampaign,
    HistoryPeriod,
)
from app.services.report_workflow import CLOSED

YIELD_PROCESS = "타정"
"""그래프가 보여 주는 수율의 공정."""

PERIOD_DAYS: dict[HistoryPeriod, int] = {"3m": 91, "6m": 182, "1y": 365}
"""과거 이력 기간 (일 단위, 달력 달이 아님). `all`은 없음 (범위 제한 없음)."""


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

    async def _product_batches(
        self, product_code: str, campaign_statuses: Sequence[str]
    ) -> tuple[Product, list[dict[str, Any]]]:
        product = await self._repository.get_product(product_code)
        if product is None:
            raise ProductCodeNotFoundError(product_code)
        rows = await self._repository.list_batches(
            product_id=product.product_id,
            campaign_statuses=campaign_statuses,
            process_name=YIELD_PROCESS,
            closed_status=CLOSED,
        )
        return product, rows

    async def list_active(self, product_code: str) -> ActiveCampaignResponse:
        product, rows = await self._product_batches(product_code, (CAMPAIGN_ACTIVE,))
        return ActiveCampaignResponse(
            product_code=product.product_code,
            product_name=product.product_name,
            campaigns=[_campaign(g) for g in _by_campaign(rows)],
        )

    async def list_history(
        self,
        product_code: str,
        period: HistoryPeriod,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> CampaignHistoryResponse:
        """타정이 끝난 배치를 캠페인별로 (운영 중·종료 캠페인 모두).

        범위 안에 완료된 배치가 하나라도 있는 캠페인을 골라 그 캠페인의 완료 배치를 전부 주고,
        그 캠페인에서 아직 시작하지 않은 배치를 `예정`으로 뒤에 붙인다. 진행 중인 배치는 뺀다.
        `date_from`·`date_to` 중 하나라도 있으면 `period` 대신 그 범위를 쓴다.

        기간은 오늘이 아니라 이 제품의 가장 최근 타정 완료일에서 거슬러 올라간다
        (과거 데이터도 보이게).
        """
        if date_from and date_to and date_from > date_to:
            raise CampaignInputError("시작일이 종료일보다 늦습니다")
        # ponytail: 제품의 배치를 전부 읽어 Python에서 거른다. 수천 건이 되면 SQL where로
        product, rows = await self._product_batches(
            product_code, (CAMPAIGN_ACTIVE, CAMPAIGN_CLOSED)
        )
        planned = [r for r in rows if batch_state(r) == "예정"]
        rows = [r for r in rows if _finished(r)]
        if date_from is None and date_to is None and period != "all" and rows:
            date_to = max(r["work_end"] for r in rows).date()
            date_from = date_to - timedelta(days=PERIOD_DAYS[period])
        # 범위에 완료된 배치가 하나라도 있는 캠페인은 완료 배치를 전부 보여 준다
        lo, hi = date_from or date.min, date_to or date.max
        hit = {r["campaign_id"] for r in rows if lo <= r["work_end"].date() <= hi}
        rows = [r for r in rows if r["campaign_id"] in hit]
        later = [r for r in planned if r["campaign_id"] in hit]
        groups = _by_campaign(sorted([*rows, *later], key=_history_order))
        groups.sort(key=lambda g: max(r["work_end"] or datetime.min for r in g), reverse=True)
        return CampaignHistoryResponse(
            product_code=product.product_code,
            product_name=product.product_name,
            date_from=date_from,
            date_to=date_to,
            batch_count=len(rows),
            campaigns=[_history_campaign(g) for g in groups],
        )


def _by_campaign(rows: Sequence[Mapping[str, Any]]) -> list[list[Mapping[str, Any]]]:
    """캠페인 순으로 정렬된 행을 캠페인별로 묶는다."""
    return [list(g) for _, g in groupby(rows, lambda r: r["campaign_id"])]


def _finished(row: Mapping[str, Any]) -> bool:
    """과거 이력의 완료 배치: 타정이 끝났고 수율이 기록됐다."""
    return row["work_end"] is not None and row["yield_pct"] is not None


def _history_order(row: Mapping[str, Any]) -> tuple:
    """캠페인 → 완료 배치(작업 시작순) → 예정 배치(제조 ID순)."""
    start = row["work_start"]
    return (row["campaign_id"], start is None, start or datetime.min, row["order_id"])


def _history_campaign(rows: Sequence[Mapping[str, Any]]) -> HistoryCampaign:
    """과거 이력 카드 하나. `rows`는 완료 배치(작업 시작순) 뒤에 예정 배치이고 완료 배치가 있다."""
    finished = [r for r in rows if _finished(r)]
    limits = [r["yield_lower_limit"] for r in finished if r["yield_lower_limit"] is not None]
    return HistoryCampaign(
        campaign_id=rows[0]["campaign_id"],
        campaign_no=rows[0]["campaign_no"],
        status=rows[0]["campaign_status"],
        yield_lower_limit=limits[-1] if limits else None,
        batch_count=len(finished),
        planned_count=len(rows) - len(finished),
        batches=[HistoryBatch(**r, state=batch_state(r)) for r in rows],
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
