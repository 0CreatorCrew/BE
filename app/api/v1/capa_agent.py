"""CAPA Agent 흐름 (안별 초안·평가 계획·유효성 평가 작성과 사람 검토, 확정).

보고서 화면(`GET/PATCH /capa/{incident_id}` 등, `app/api/v1/capa.py`)과 같은 prefix를 쓰고
경로는 `/capa/{incident_id}/agent/…` 아래에 둔다. 조치 ID는 보고서 화면과 같은 `CA-R1-01`.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Path, status
from fastapi.responses import StreamingResponse

from app.api import sse
from app.api.deps import CapaAgentServiceDep, CurrentProfileDep, get_person_id
from app.core.exceptions import CapaInputError
from app.schemas.capa_agent import ActionType, Stage
from app.schemas.capa_review import (
    ActionReview,
    ApproveRequest,
    CapaPlanResponse,
    CapaProgressEvent,
    CapaProgressResponse,
    CapaReviewResponse,
    CapaRunAccepted,
    CapaStartRequest,
    FinalizeRequest,
    RejectRequest,
)
from app.services import report_workflow as wf

# 모든 CAPA Agent API는 로그인이 필요하고, 이 배치의 품질 담당자(incident_report.qa_id)만 시작·결정·
# 확정할 수 있다 (보고서 화면과 같은 규칙). 승인자·확정자는 세션의 사람, 요청 body는 믿지 않는다.
router = APIRouter(
    prefix="/capa",
    tags=["capa-agent"],
    dependencies=[Depends(get_person_id)],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"description": "로그인이 필요함"},
        status.HTTP_403_FORBIDDEN: {"description": "이 배치의 품질 담당자가 아님"},
        status.HTTP_404_NOT_FOUND: {"description": "발생보고서·RCA 보고서·채택 원인이 없음"},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"description": "조치 ID 형식이 틀림"},
        status.HTTP_409_CONFLICT: {
            "description": (
                "지금 할 수 없음 (초안·평가 계획·확정은 `CAPA 보고서 작성 중`, 유효성 평가는 "
                "`CAPA 진행 중`에서만. 실행 중, 버전 바뀜, 이미 확정)"
            )
        },
    },
)

_STAGES: dict[str, Stage] = {"draft": "초안", "plan": "평가 계획", "eval": "유효성 평가"}

ActionIdPath = Annotated[
    str,
    Path(
        description="조치 ID (보고서 화면과 같음). CA-R1-01 = 원인 R1의 시정조치, PA- = 예방조치",
        examples=["CA-R1-01"],
    ),
]
StagePath = Annotated[
    Literal["draft", "plan", "eval"],
    Path(description="draft 조치 초안 · plan 유효성 평가 계획 · eval 유효성 평가 (확정 뒤)"),
]


def _action(action_id: str) -> tuple[ActionType, int]:
    """CA-R1-01 → (시정조치, 1). 형식이 아니면 422."""
    parsed = wf.parse_action_code(action_id)
    if parsed is None:
        raise CapaInputError(f"invalid action id: {action_id}")
    return parsed  # type: ignore[return-value]


@router.post(
    "/{incident_id}/agent",
    status_code=status.HTTP_202_ACCEPTED,
    summary="CAPA 작성 시작·이어 가기 (할 일이 남은 안만)",
    description=(
        "보통은 자동으로 시작된다: RCA 보고서 승인(→ `CAPA 보고서 작성 중`) 뒤 초안 작성, "
        "CAPA 보고서 승인(→ `CAPA 진행 중`, 조치 완료로 가정) 뒤 유효성 평가. "
        "자동 시작이 실패했거나 작성이 깨졌을 때 이 API로 다시 시작한다. "
        "채택 원인 × CA·PA마다 할 일이 남은 안의 흐름을 백그라운드로 진행한다. "
        "새 안은 초안부터 쓰고, 작성에 실패한 안은 다시 쓰고, 저장된 승인·반려가 "
        "흐름에 반영되지 않았으면 그 결정으로 이어 간다. 흐름이 검토 이력과 "
        "어긋났으면(흐름 유실 등) 이력대로 다시 세운다 (검토 대기인 안은 다시 쓰지 않는다). "
        "검토를 기다리는 안·끝난 안은 건드리지 않는다. "
        "실행 중이거나 할 일이 없으면 409."
    ),
)
async def start_capa(
    incident_id: int,
    service: CapaAgentServiceDep,
    profile: CurrentProfileDep,
    request: Annotated[CapaStartRequest | None, Body()] = None,
) -> CapaRunAccepted:
    return await service.start(incident_id, request or CapaStartRequest(), profile)


_SSE_RESPONSE = sse.response_doc(
    "SSE. 연결 직후 `data: <CapaProgressEvent JSON>`(전체 스냅샷) 1줄, 이후 작성 진행이 바뀔 "
    "때마다 전체 스냅샷. 실행 중인 작성이 없어지면 마지막 스냅샷 뒤에 `data: [DONE]`. "
    "변화가 없으면 15초마다 `: ping`. 10분이 지나면 [DONE] 없이 닫히며 재연결하면 "
    "스냅샷부터 다시 받는다."
)


@router.get("/{incident_id}/agent/progress", summary="CAPA 작성 진행 (안별 작성 중·완료·실패)")
async def get_capa_progress(incident_id: int, service: CapaAgentServiceDep) -> CapaProgressResponse:
    return await service.get_progress(incident_id)


@router.get(
    "/{incident_id}/agent/events",
    summary="CAPA 작성 진행 구독 (SSE)",
    description=(
        "DB에 저장된 진행 기록만 보낸다. 연결이 끊겨도 작성은 계속되고, 다시 연결하면 그 시점의 "
        "스냅샷부터 받는다. 작성 중에 승인·반려로 이어 쓰는 실행이 시작되면 같은 구독에서 보인다. "
        "작성 중인 실행이 없으면 스냅샷 뒤 `[DONE]`으로 닫히므로, 그 뒤 승인·반려로 다시 쓰기가 "
        "시작되면 다시 연결한다. "
        "작성 기록이 없으면 404. 작성이 끝나면 `GET /capa/{incident_id}/agent`로 검토 현황을 "
        "다시 읽는다."
    ),
    response_class=StreamingResponse,
    responses=_SSE_RESPONSE,
)
async def stream_capa_progress(incident_id: int, service: CapaAgentServiceDep) -> StreamingResponse:
    events = await service.watch_progress(incident_id)
    return sse.sse_response(
        sse.snapshots(
            events, lambda p: CapaProgressEvent(content=p), finished=lambda p: not p.writing
        )
    )


@router.get(
    "/{incident_id}/agent",
    summary="CAPA 검토 현황 (조치별 현재 버전·상태·이력)",
    description="원인 × CA·PA마다 초안과 평가 계획의 현재 버전, 반려 사유를 포함한 이력.",
)
async def get_capa_review(incident_id: int, service: CapaAgentServiceDep) -> CapaReviewResponse:
    return await service.get_review(incident_id)


@router.post(
    "/{incident_id}/agent/actions/{action_id}/{stage}/approve",
    summary="검토 대기 버전 승인",
    description=(
        "`expected_revision`이 현재 검토 대기 버전과 같을 때만 승인한다 (아니면 409). "
        "초안을 승인하면 같은 흐름이 평가 계획을 바로 쓰기 시작하고, 평가 계획을 승인하면 "
        "조치 대기로 멈춘다 (확정 → CAPA 보고서 승인을 기다림). "
        "유효성 평가(eval, `CAPA 진행 중`)를 승인하면 평가 결과·판정·평가 배치를 "
        "`capa_action`·`capa_eval_batch`에 쓰고 흐름이 끝난다. "
        "모든 안의 평가가 승인되면 유효성 평가 보고서(`capa_effectiveness_review`) "
        "초안을 채운다. "
        "흐름이 그 버전에서 멈춰 있지 않거나 화면의 안과 내용이 다르면 409 — "
        "시작(POST /capa/{incident_id}/agent)으로 흐름을 이력대로 맞춘 뒤 다시 결정한다."
    ),
)
async def approve_action(
    incident_id: int,
    action_id: ActionIdPath,
    stage: StagePath,
    request: ApproveRequest,
    service: CapaAgentServiceDep,
    profile: CurrentProfileDep,
) -> ActionReview:
    action_type, cause_no = _action(action_id)
    return await service.approve(
        incident_id, action_type, cause_no, _STAGES[stage], request, profile
    )


@router.post(
    "/{incident_id}/agent/actions/{action_id}/{stage}/reject",
    summary="검토 대기 버전 반려 (사유 필수, 바로 다시 작성)",
    description=(
        "반려 사유를 Agent에 넘겨 같은 단계의 새 버전을 쓴다. `expected_revision`이 다르면 409. "
        "흐름이 그 버전에서 멈춰 있지 않거나 화면의 안과 내용이 다를 때도 409 (승인과 같다)."
    ),
)
async def reject_action(
    incident_id: int,
    action_id: ActionIdPath,
    stage: StagePath,
    request: RejectRequest,
    service: CapaAgentServiceDep,
    profile: CurrentProfileDep,
) -> ActionReview:
    action_type, cause_no = _action(action_id)
    return await service.reject(
        incident_id, action_type, cause_no, _STAGES[stage], request, profile
    )


@router.post(
    "/{incident_id}/agent/finalize",
    status_code=status.HTTP_201_CREATED,
    summary="CAPA 확정 (담당자·부서·기한·합격기준 입력) → CAPA 보고서 초안",
    description=(
        "`CAPA 보고서 작성 중`에서 모든 채택 원인의 CA·PA가 초안·평가 계획 모두 승인된 뒤에만 "
        "가능하다 (아니면 409). `capa_plan`과 `capa_action`을 한 번에 만든다 = CAPA 보고서 "
        "초안 (`GET/PATCH /capa/{incident_id}`). 이어서 CAPA 보고서를 승인하면(`POST "
        "/capa/{incident_id}/approve`) 조치 완료로 가정하고 유효성 평가가 자동으로 시작된다. "
        "일탈 배치 다음 배치(같은 제품·공정, 최대 5개)의 수율로 유효 / 미흡 / 판단 보류를 "
        "판정하고 검토 대기로 멈춘다 → `…/agent/actions/{action_id}/eval/approve`."
    ),
)
async def finalize_capa(
    incident_id: int,
    request: FinalizeRequest,
    service: CapaAgentServiceDep,
    profile: CurrentProfileDep,
) -> CapaPlanResponse:
    return await service.finalize(incident_id, request, profile)
