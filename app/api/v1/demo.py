"""라이브 시연 배치 적재·삭제, CAPA 조치 수행. local·dev에서만 등록한다 (`app/main.py`)."""

from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import CurrentProfileDep, DemoServiceDep
from app.schemas.demo import DemoActionsPerformed, DemoBatchDeleted, DemoBatchLoaded
from app.schemas.error import ErrorResponse

router = APIRouter(prefix="/demo", tags=["demo"])

BatchNo = Annotated[str, Path(max_length=50, description="시연 배치 번호", examples=["851"])]
IncidentId = Annotated[int, Path(ge=1, description="시연 배치의 사건 ID (적재 응답의 incident_id)")]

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
        "851은 850이, 852는 851이 먼저 있어야 한다. "
        "시연에서 852는 조치 수행(`POST /demo/capa/{incident_id}/actions`)이 적재하므로 "
        "따로 부르지 않아도 된다. "
        "기록의 모든 일시는 적재 시각 기준이다 (타정 종료 = 적재 시각, 간격은 원본 그대로). "
        "타정 시작이 앞 배치의 타정 종료보다 이르면 앞 배치 종료 1분 뒤에 시작한 것으로 찍는다. "
        "예정 제조지시의 지시일은 바꾸지 않는다."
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
    "/capa/{incident_id}/actions",
    summary="시연 CAPA 조치 수행 (CA·PA 한 번에)",
    description=(
        "CAPA 보고서를 승인한 뒤, 현장 대신 이 사건의 시정조치(CA)·예방조치(PA)를 모두 완료로 "
        "기록한다 (수행일·수행 증빙). 요청 본문은 없다. 조치 후 배치(851 사건이면 852)가 "
        "아직 없으면 같은 트랜잭션에서 적재한다 (`loaded_batch`, 일시는 이 호출 시각 기준). "
        "커밋한 뒤 CAPA Agent가 "
        "그 배치로 유효성 평가 초안을 쓰기 시작하고, 끝나면 공정 엔지니어·품질 담당자에게 "
        "알린다. 그 배치의 담당자만 부를 수 있다."
    ),
    responses={
        **_ERRORS,
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "이 배치의 공정 엔지니어·품질 담당자가 아님",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "사건이 없음, 시연 배치의 사건이 아님, CAPA 보고서가 없음",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "'CAPA 진행 중'이 아님 (CAPA 보고서 승인 전 등), 이미 수행함",
        },
    },
)
async def perform_demo_actions(
    incident_id: IncidentId, profile: CurrentProfileDep, service: DemoServiceDep
) -> DemoActionsPerformed:
    return await service.perform_actions(incident_id, profile)
