"""캠페인 (수율 대시보드 상단 그래프, 과거 이력 조회)."""

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query, status

from app.api.deps import CampaignServiceDep, CurrentProfileDep
from app.schemas.campaign import (
    ActiveCampaignResponse,
    CampaignHistoryResponse,
    HistoryPeriod,
)
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/campaigns", tags=["campaigns"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "제품 코드 없음"},
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "DB 미설정·접속 실패",
    },
}


@router.get(
    "/active",
    summary="제품 코드별 운영 중인 캠페인과 배치별 타정 수율 (수율 대시보드 상단 그래프)",
    description=(
        "운영 중인 캠페인마다 시작 일시, 수율 하한·상한, 하한 아래 배치 수와 그 제품의 모든 배치를 "
        "돌려준다 (페이지 없음). 배치는 작업 시작순이고 시작 전 배치는 뒤에 온다. "
        "운영 중인 캠페인이 없으면 `campaigns`가 빈 목록이다."
    ),
    responses=_ERRORS,
)
async def list_active_campaigns(
    profile: CurrentProfileDep,
    service: CampaignServiceDep,
    product_code: Annotated[
        str, Query(min_length=1, max_length=20, description="제품 코드 (예: 13)")
    ],
) -> ActiveCampaignResponse:
    return await service.list_active(product_code)


@router.get(
    "/history",
    summary="제품 코드별 타정 완료 배치를 캠페인별로 (과거 이력 조회)",
    description=(
        "범위 안에 타정이 끝난 배치가 하나라도 있는 캠페인(운영 중·종료)을 골라, 그 캠페인의 "
        "완료 배치를 전부 카드로 돌려준다 (최근 캠페인부터, 배치는 작업 시작순). "
        "`period`(3m·6m·1y)는 오늘이 아니라 이 제품의 가장 최근 타정 완료일에서 거슬러 "
        "올라간다. `date_from`·`date_to` 중 하나라도 주면 `period` 대신 그 범위(양끝 포함)."
    ),
    responses={
        **_ERRORS,
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ErrorResponse,
            "description": "잘못된 기간 (시작일 > 종료일 등)",
        },
    },
)
async def list_campaign_history(
    profile: CurrentProfileDep,
    service: CampaignServiceDep,
    product_code: Annotated[
        str, Query(min_length=1, max_length=20, description="제품 코드 (예: 17)")
    ],
    period: Annotated[
        HistoryPeriod, Query(description="3m(91일) | 6m(182일) | 1y(365일) | all")
    ] = "3m",
    date_from: Annotated[date | None, Query(description="직접 지정 시작일 (포함)")] = None,
    date_to: Annotated[date | None, Query(description="직접 지정 종료일 (포함)")] = None,
) -> CampaignHistoryResponse:
    return await service.list_history(product_code, period, date_from, date_to)
