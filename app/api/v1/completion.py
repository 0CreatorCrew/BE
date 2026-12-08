"""완료보고서 (화면: 완료 보고서, 품질 담당자). 경로의 ID는 사건(발생보고서) ID다."""

from fastapi import APIRouter

from app.api import report_docs
from app.api.deps import CompletionServiceDep, CurrentProfileDep
from app.schemas.completion import CompletionResponse, CompletionUpdate

router = APIRouter(prefix="/completion", tags=["completion"])


@router.get(
    "/{incident_id}",
    summary="완료보고서 상세",
    description=(
        "1 발생 및 보고 정보, 2 발생 및 수율 상세, 3 근본원인 조사 결과, 4 조치 확인 및 RCA 조사 "
        "결론, 5 QA 검토 및 조사 완료. 1~4절은 각 보고서에서 모은 읽기 전용 값이다. "
        "유효성 평가를 완료하기 전(초안 없음)이면 404."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_completion_report(
    incident_id: int, profile: CurrentProfileDep, service: CompletionServiceDep
) -> CompletionResponse:
    return await service.get(incident_id, profile)


@router.patch(
    "/{incident_id}",
    summary="완료보고서 저장 (QA 검토 칸)",
    description=(
        "최종 처분 상태(출하 승인 | 폐기 | 재가공)와 QA 검토 의견 중 바뀐 칸만 저장한다. "
        "이 배치의 품질 담당자만, '완료보고서 작성 중'에서만 저장할 수 있다."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def update_completion_report(
    incident_id: int,
    request: CompletionUpdate,
    profile: CurrentProfileDep,
    service: CompletionServiceDep,
) -> CompletionResponse:
    return await service.update(incident_id, request, profile)


@router.post(
    "/{incident_id}/approve",
    summary="완료보고서 작성 완료 → 사건 종결",
    description=(
        "CAPA 보고서 승인(`POST /capa/{incident_id}/report/approve`) 전이면 "
        "409(`capa_report_pending`). "
        "최종 처분 상태·QA 검토 의견이 비어 있으면 422와 `missing_fields`. QA 승인자·승인 "
        "일시를 기록하고 사건을 '완료'로 종결하며, 공정 엔지니어에게 `완료보고서 승인` 알림이 "
        "간다. 이후 모든 보고서는 읽기 전용. 이미 종결했으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_completion_report(
    incident_id: int, profile: CurrentProfileDep, service: CompletionServiceDep
) -> CompletionResponse:
    return await service.approve(incident_id, profile)
