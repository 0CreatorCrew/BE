from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Body, Query, status
from fastapi.responses import StreamingResponse

from app.api import report_docs, sse
from app.api.deps import (
    AuthenticatedUserIdDep,
    CurrentProfileDep,
    RcaReportServiceDep,
    RcaServiceDep,
)
from app.schemas.error import ErrorResponse
from app.schemas.incident import ReportApproveRequest
from app.schemas.investigation import Category6M
from app.schemas.rca import (
    RcaEvidenceResponse,
    RcaProgressEvent,
    RcaProgressResponse,
    RcaResultResponse,
    RcaRunAccepted,
    RcaStartRequest,
)
from app.schemas.rca_report import RcaReportResponse, RcaReportUpdate

router = APIRouter(prefix="/rca", tags=["rca"])

_SSE_RESPONSE = sse.response_doc(
    "SSE. 연결 직후 `data: <RcaProgressEvent JSON>`(전체 스냅샷) 1줄, 이후 진행이 바뀔 "
    "때마다 전체 스냅샷. 실행이 끝나면 마지막 스냅샷 뒤에 `data: [DONE]`. "
    "변화가 없으면 15초마다 `: ping`. 10분이 지나면 [DONE] 없이 닫히며 재연결하면 "
    "스냅샷부터 다시 받는다."
)


@router.post(
    "/{incident_id}",
    status_code=status.HTTP_202_ACCEPTED,
    summary="RCA 분석 시작 (다시 분석 포함)",
    description=(
        "발생보고서가 'RCA 진행 중' 또는 'RCA 보고서 작성 중'일 때 RCA Agent를 백그라운드로 "
        "시작한다. 진행은 `GET /rca/{incident_id}/progress`로 폴링한다. "
        "시작할 수 없으면 409이고 원인은 `code`로 구별한다: "
        "`rca_running`(이미 실행 중 → 진행 화면 연결), "
        "`rca_locked`(CAPA 계획이 있어 잠김), `rca_invalid_status`(시작할 수 없는 상태)."
    ),
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "시작할 수 없음 (`code`: rca_running | rca_locked | rca_invalid_status)",
        }
    },
)
async def start_rca(
    incident_id: int,
    service: RcaServiceDep,
    authenticated_user_id: AuthenticatedUserIdDep,
    request: Annotated[RcaStartRequest | None, Body()] = None,
) -> RcaRunAccepted:
    return await service.start(
        incident_id,
        request or RcaStartRequest(),
        service.resolve_end_user(authenticated_user_id),
    )


@router.get("/{incident_id}/progress", summary="RCA 진행 상태 (지금 단계, 6M 칸, 한 일)")
async def get_rca_progress(incident_id: int, service: RcaServiceDep) -> RcaProgressResponse:
    return await service.get_progress(incident_id)


@router.get(
    "/{incident_id}/events",
    summary="RCA 진행 상황 구독 (SSE)",
    description=(
        "DB에 저장된 진행 기록만 보낸다. 연결이 끊겨도 분석은 계속되고, 다시 연결하면 "
        "그 시점의 실제 진행 상태 스냅샷부터 받는다. 실행 기록이 없으면 404."
    ),
    response_class=StreamingResponse,
    responses=_SSE_RESPONSE,
)
async def stream_rca_progress(incident_id: int, service: RcaServiceDep) -> StreamingResponse:
    events = await service.watch_progress(incident_id)
    return sse.sse_response(_progress_sse(events))


async def _progress_sse(events: AsyncIterator[RcaProgressResponse | None]) -> AsyncIterator[str]:
    yield sse.retry()
    async for progress in events:
        if progress is None:
            yield sse.PING
            continue
        yield sse.data(RcaProgressEvent(content=progress))
        if progress.run.status != "running":
            yield sse.DONE


@router.get("/{incident_id}", summary="RCA 결과 (원인 후보, 영향을 준 인자, 6M, 5 Why)")
async def get_rca_result(incident_id: int, service: RcaServiceDep) -> RcaResultResponse:
    return await service.get_result(incident_id)


@router.get("/{incident_id}/evidence", summary="근거 자료 (6M 탭 하나)")
async def get_rca_evidence(
    incident_id: int,
    service: RcaServiceDep,
    category_6m: Annotated[Category6M, Query(description="6M 범주 (예: 방법)")],
) -> RcaEvidenceResponse:
    return await service.get_evidence(incident_id, category_6m)


# ── RCA 보고서 (편집 → 품질 담당자에게 보내기 → 승인) ─────────────────────────────


@router.get(
    "/{incident_id}/report",
    summary="RCA 보고서 상세 (편집·검토 화면)",
    description=(
        "6개 절(조사 기본정보, 관찰된 문제, 특성요인도 및 6M, 채택된 근본원인, 가설별 5 Why, "
        "원인 미확정 시). 칸마다 `state`: editable(수정) | edited(고침) | locked(잠김). "
        "`unconfirmed_count`는 미확인 가설 수. RCA 보고서가 아직 없으면 404."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_rca_report(
    incident_id: int, profile: CurrentProfileDep, service: RcaReportServiceDep
) -> RcaReportResponse:
    return await service.get(incident_id, profile)


@router.patch(
    "/{incident_id}/report",
    summary="RCA 보고서 저장 (바꾼 칸만)",
    description=(
        "`fields`에 칸 키 → 값으로 보낸다 (예: `observed_problem`, `root_cause:1:cause_desc`). "
        "실제로 바뀐 칸만 저장하고 고친 사람·일시를 남긴다(다시 분석해도 덮어쓰지 않음). "
        "잠긴 칸(채택 근거·가설·5 Why 행)이나 없는 칸은 422. 이 배치의 공정 엔지니어만, "
        "'RCA 보고서 작성 중'에서만 저장할 수 있다."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def update_rca_report(
    incident_id: int,
    request: RcaReportUpdate,
    profile: CurrentProfileDep,
    service: RcaReportServiceDep,
) -> RcaReportResponse:
    return await service.update(incident_id, request, profile)


@router.post(
    "/{incident_id}/report/submit",
    summary="RCA 보고서를 품질 담당자에게 보내기",
    description=(
        "담당부서·조사 범위·관찰된 문제가 비어 있으면 422와 `missing_fields`. 보내면 "
        "'RCA 보고서 검토 중'이 되고 이 배치의 품질 담당자에게 `RCA 보고서` 알림이 간다 "
        "(알림 목록·SSE로 받음). 이미 보냈으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def submit_rca_report(
    incident_id: int,
    request: ReportApproveRequest,
    profile: CurrentProfileDep,
    service: RcaReportServiceDep,
) -> RcaReportResponse:
    return await service.submit(incident_id, request, profile)


@router.post(
    "/{incident_id}/report/approve",
    summary="RCA 보고서 승인 (품질 담당자)",
    description=(
        "이 배치의 품질 담당자가 'RCA 보고서 검토 중'인 보고서를 승인하면 "
        "'CAPA 보고서 작성 중'이 된다. 이미 승인했으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_rca_report(
    incident_id: int,
    request: ReportApproveRequest,
    profile: CurrentProfileDep,
    service: RcaReportServiceDep,
) -> RcaReportResponse:
    return await service.approve(incident_id, request, profile)
