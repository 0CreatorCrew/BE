from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Body, Query, status
from fastapi.responses import StreamingResponse

from app.api.deps import AuthenticatedUserIdDep, RcaServiceDep
from app.schemas.investigation import Category6M
from app.schemas.rca import (
    RcaEvidenceResponse,
    RcaProgressEvent,
    RcaProgressResponse,
    RcaResultResponse,
    RcaRunAccepted,
    RcaStartRequest,
)

router = APIRouter(prefix="/rca", tags=["rca"])

SSE_RETRY_MS = 3000
_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
_SSE_RESPONSE = {
    status.HTTP_200_OK: {
        "description": (
            "SSE. 연결 직후 `data: <RcaProgressEvent JSON>`(전체 스냅샷) 1줄, 이후 진행이 바뀔 "
            "때마다 전체 스냅샷. 실행이 끝나면 마지막 스냅샷 뒤에 `data: [DONE]`. "
            "변화가 없으면 15초마다 `: ping`. 10분이 지나면 [DONE] 없이 닫히며 재연결하면 "
            "스냅샷부터 다시 받는다."
        ),
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


@router.post(
    "/{incident_id}",
    status_code=status.HTTP_202_ACCEPTED,
    summary="RCA 분석 시작 (다시 분석 포함)",
    description=(
        "발생보고서가 'RCA 진행 중' 또는 'RCA 보고서 작성 중'일 때 RCA Agent를 백그라운드로 "
        "시작한다. 진행은 `GET /rca/{incident_id}/progress`로 폴링한다. "
        "이미 실행 중이거나 CAPA 계획이 있으면 409."
    ),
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
    return StreamingResponse(
        _progress_sse(events), media_type="text/event-stream", headers=_SSE_HEADERS
    )


async def _progress_sse(events: AsyncIterator[RcaProgressResponse | None]) -> AsyncIterator[str]:
    yield f"retry: {SSE_RETRY_MS}\n\n"
    async for progress in events:
        if progress is None:
            yield ": ping\n\n"
            continue
        yield f"data: {RcaProgressEvent(content=progress).model_dump_json()}\n\n"
        if progress.run.status != "running":
            yield "data: [DONE]\n\n"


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
