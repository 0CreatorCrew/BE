from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Path, status

from app.api.deps import CapaServiceDep, PersonIdDep, get_person_id
from app.schemas.capa import (
    ActionReview,
    ApproveRequest,
    CapaPlanResponse,
    CapaReviewResponse,
    CapaRunAccepted,
    CapaStartRequest,
    FinalizeRequest,
    RejectRequest,
)
from app.schemas.capa_agent import ActionType, Stage

# 모든 CAPA API는 로그인이 필요하다 (승인자·확정자는 세션의 person_id, 요청 body는 믿지 않는다).
router = APIRouter(
    prefix="/capa",
    tags=["capa"],
    dependencies=[Depends(get_person_id)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "로그인이 필요함"},
        status.HTTP_404_NOT_FOUND: {"description": "발생보고서·RCA 보고서·채택 원인이 없음"},
        status.HTTP_409_CONFLICT: {
            "description": "지금 할 수 없음 (CAPA 단계 아님, 실행 중, 버전 바뀜, 이미 확정)"
        },
    },
)

_ACTION_TYPES: dict[str, ActionType] = {"CA": "시정조치", "PA": "예방조치"}
_STAGES: dict[str, Stage] = {"draft": "초안", "plan": "평가 계획"}

CodePath = Annotated[Literal["CA", "PA"], Path(description="CA 시정조치 · PA 예방조치")]
CauseNoPath = Annotated[int, Path(ge=1, description="채택 근본원인 번호 (R1 → 1)")]
StagePath = Annotated[
    Literal["draft", "plan"], Path(description="draft 조치 초안 · plan 유효성 평가 계획")
]


@router.post(
    "/{incident_id}",
    status_code=status.HTTP_202_ACCEPTED,
    summary="CAPA 초안 작성 시작 (못 쓴 안만 다시 작성 포함)",
    description=(
        "RCA가 넘겨 `CAPA 진행 중`(또는 `CAPA 보고서 작성 중`)인 발생보고서의 채택 원인마다 "
        "CA·PA 초안을 백그라운드로 쓴다. 이미 쓴 안은 건드리지 않고, 실패한 안만 다시 쓴다. "
        "실행 중이거나 쓸 것이 없거나 이미 확정됐으면 409."
    ),
)
async def start_capa(
    incident_id: int,
    service: CapaServiceDep,
    person_id: PersonIdDep,
    request: Annotated[CapaStartRequest | None, Body()] = None,
) -> CapaRunAccepted:
    return await service.start(incident_id, request or CapaStartRequest(), person_id)


@router.get(
    "/{incident_id}",
    summary="CAPA 검토 현황 (조치별 현재 버전·상태·이력)",
    description="원인 × CA·PA마다 초안과 평가 계획의 현재 버전, 반려 사유를 포함한 이력.",
)
async def get_capa_review(incident_id: int, service: CapaServiceDep) -> CapaReviewResponse:
    return await service.get_review(incident_id)


@router.post(
    "/{incident_id}/actions/{code}/{cause_no}/{stage}/approve",
    summary="검토 대기 버전 승인",
    description=(
        "`expected_revision`이 현재 검토 대기 버전과 같을 때만 승인한다 (아니면 409). "
        "초안을 승인하면 평가 계획 작성이 바로 시작된다."
    ),
)
async def approve_action(
    incident_id: int,
    code: CodePath,
    cause_no: CauseNoPath,
    stage: StagePath,
    request: ApproveRequest,
    service: CapaServiceDep,
    person_id: PersonIdDep,
) -> ActionReview:
    return await service.approve(
        incident_id, _ACTION_TYPES[code], cause_no, _STAGES[stage], request, person_id
    )


@router.post(
    "/{incident_id}/actions/{code}/{cause_no}/{stage}/reject",
    summary="검토 대기 버전 반려 (사유 필수, 바로 다시 작성)",
    description="반려 사유를 Agent에 넘겨 새 버전을 쓴다. `expected_revision`이 다르면 409.",
)
async def reject_action(
    incident_id: int,
    code: CodePath,
    cause_no: CauseNoPath,
    stage: StagePath,
    request: RejectRequest,
    service: CapaServiceDep,
    person_id: PersonIdDep,
) -> ActionReview:
    return await service.reject(
        incident_id, _ACTION_TYPES[code], cause_no, _STAGES[stage], request, person_id
    )


@router.post(
    "/{incident_id}/finalize",
    status_code=status.HTTP_201_CREATED,
    summary="CAPA 확정 (담당자·부서·기한·합격기준 입력)",
    description=(
        "모든 채택 원인의 CA·PA가 초안·평가 계획 모두 승인된 뒤에만 가능하다 (아니면 409). "
        "`capa_plan`과 `capa_action`을 한 번에 만든다."
    ),
)
async def finalize_capa(
    incident_id: int,
    request: FinalizeRequest,
    service: CapaServiceDep,
    person_id: PersonIdDep,
) -> CapaPlanResponse:
    return await service.finalize(incident_id, request, person_id)
