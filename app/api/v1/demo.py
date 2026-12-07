"""라이브 시연 배치 적재. local·dev에서만 등록한다 (`app/main.py`)."""

from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentProfileDep, DemoServiceDep
from app.schemas.demo import DemoBatchLoaded
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/demo", tags=["demo"])

BatchNo = Annotated[str, Path(max_length=50, description="시연 배치 번호", examples=["851"])]

_ERRORS = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"},
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse, "description": "시연 배치가 아님"},
    status.HTTP_503_SERVICE_UNAVAILABLE: {
        "model": ErrorResponse,
        "description": "DB 미설정·접속 실패",
    },
}


@router.post(
    "/batches/{batch_no}",
    status_code=status.HTTP_201_CREATED,
    summary="시연 배치 적재",
    description=(
        "시연 배치(851, 852)의 제조·타정·IPC 기록을 DB에 넣고 수율을 하한·상한과 대조한다. "
        "벗어나면 발생보고서 초안을 쓰고 담당 공정 엔지니어·품질 담당자에게 알림을 보낸다. "
        "요청 본문은 없다. "
        "851은 850이, 852는 851이 먼저 있어야 한다."
    ),
    responses={
        **_ERRORS,
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "이미 적재됨, 앞 배치가 없음",
        },
    },
)
async def load_demo_batch(
    batch_no: BatchNo, profile: CurrentProfileDep, service: DemoServiceDep
) -> DemoBatchLoaded:
    return await service.load(batch_no)
