"""라이브 시연 배치 적재·삭제, CAPA 조치 수행. local·dev에서만 등록한다 (`app/main.py`)."""

from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentProfileDep, DemoServiceDep
from app.schemas.demo import ActionCode, DemoActionsPerformed, DemoBatchDeleted, DemoBatchLoaded
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/demo", tags=["demo"])

BatchNo = Annotated[str, Path(max_length=50, description="시연 배치 번호", examples=["851"])]

_ERRORS = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"},
    status.HTTP_404_NOT_FOUND: {
        "model": ErrorResponse,
        "description": "시연 배치가 아니거나 없음",
    },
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


@router.delete(
    "/batches/{batch_no}",
    summary="시연 배치와 파생 데이터 삭제 (처음부터 다시 시연)",
    description=(
        "시연 배치의 제조 기록과 그 배치에서 생긴 알림·발생보고서·RCA·CAPA·유효성 평가·"
        "완료보고서를 모두 지운다. 실행 중인 RCA·CAPA도 멈춘다. 851을 지우면 852도 함께 지운다. "
        "시연 배치가 아닌 배치(716~718, 850)는 지울 수 없다."
    ),
    responses=_ERRORS,
)
async def delete_demo_batch(
    batch_no: BatchNo, profile: CurrentProfileDep, service: DemoServiceDep
) -> DemoBatchDeleted:
    return await service.delete(batch_no)


@router.post(
    "/batches/{batch_no}/actions/{action_type}",
    summary="시연 CAPA 조치 수행 (CA·PA)",
    description=(
        "CAPA 보고서를 승인한 뒤, 현장 대신 시정조치(CA) 또는 예방조치(PA)를 모두 완료로 기록한다 "
        "(수행일·수행 증빙). 요청 본문은 없다. CA와 PA가 모두 끝나면 품질 담당자에게 "
        "`CAPA 수행 완료` 알림을 보내고 CAPA Agent가 유효성 평가 초안을 쓰기 시작한다. "
        "852를 먼저 적재하면 조치 후 배치로 평가한다."
    ),
    responses={
        **_ERRORS,
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "시연 배치가 아님, 적재되지 않음, CAPA 보고서가 없음",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "'CAPA 진행 중'이 아님 (CAPA 보고서 승인 전 등), 이미 수행함",
        },
    },
)
async def perform_demo_actions(
    batch_no: BatchNo,
    action_type: Annotated[ActionCode, Path(description="CA 시정조치 | PA 예방조치")],
    profile: CurrentProfileDep,
    service: DemoServiceDep,
) -> DemoActionsPerformed:
    return await service.perform_actions(batch_no, action_type)
