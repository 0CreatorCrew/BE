"""캠페인 (수율 대시보드 상단 그래프)."""

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import CampaignServiceDep, CurrentProfileDep
from app.schemas.campaign import ActiveCampaignResponse
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/campaigns", tags=["campaigns"])


@router.get(
    "/active",
    summary="제품 코드별 운영 중인 캠페인과 배치별 타정 수율 (수율 대시보드 상단 그래프)",
    description=(
        "운영 중인 캠페인마다 시작 일시, 수율 하한·상한, 하한 아래 배치 수와 그 제품의 모든 배치를 "
        "돌려준다 (페이지 없음). 배치는 작업 시작순이고 시작 전 배치는 뒤에 온다. "
        "운영 중인 캠페인이 없으면 `campaigns`가 빈 목록이다."
    ),
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "제품 코드 없음"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "DB 미설정·접속 실패",
        },
    },
)
async def list_active_campaigns(
    profile: CurrentProfileDep,
    service: CampaignServiceDep,
    product_code: Annotated[
        str, Query(min_length=1, max_length=20, description="제품 코드 (예: 13)")
    ],
) -> ActiveCampaignResponse:
    return await service.list_active(product_code)
