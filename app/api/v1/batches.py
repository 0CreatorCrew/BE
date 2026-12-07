"""배치 (수율 대시보드 배치 카드)."""

from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import BatchServiceDep, CurrentProfileDep
from app.schemas.batch import BatchCardResponse
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/batches", tags=["batches"])


@router.get(
    "/{batch_no}/card",
    summary="배치 카드: 공정 진행 상태, 수율·양품 수, 같은 주성분 로트 평균 비교",
    description=(
        "수율 대시보드 그래프에서 배치를 눌렀을 때 열리는 카드. 공정마다 완료·진행 중·수행 전, "
        "지금 볼 공정의 수율·하한·상한·양품 수·설비·로트, 같은 주성분 로트를 쓴 다른 배치들의 "
        "평균과 비교한 값을 돌려준다. 발생보고서 초안과 승인은 `incident.incident_id`로 "
        "`/incidents/{incident_id}` API를 부른다."
    ),
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "배치 없음"},
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "DB 미설정·접속 실패",
        },
    },
)
async def get_batch_card(
    batch_no: Annotated[str, Path(max_length=50, description="배치 번호 (예: 851)")],
    profile: CurrentProfileDep,
    service: BatchServiceDep,
) -> BatchCardResponse:
    return await service.get_card(batch_no)
