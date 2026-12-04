from typing import Annotated

from fastapi import APIRouter, Body, Query, status

from app.api.deps import AuthenticatedUserIdDep, RcaServiceDep
from app.schemas.investigation import Category6M
from app.schemas.rca import (
    RcaEvidenceResponse,
    RcaProgressResponse,
    RcaResultResponse,
    RcaRunAccepted,
    RcaStartRequest,
)

router = APIRouter(prefix="/rca", tags=["rca"])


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
