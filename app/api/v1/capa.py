"""CAPA 보고서·조치 이행 기록·유효성 평가 (화면: CAPA 보고서, 조치 이행 기록 모달, 유효성 평가).

경로의 ID는 사건(발생보고서) ID다. CAPA 초안이 아직 없으면 404.
"""

from fastapi import APIRouter

from app.api import report_docs
from app.api.deps import CapaServiceDep, CurrentProfileDep, EffectivenessServiceDep
from app.schemas.capa import (
    CapaActionListResponse,
    CapaActionRecord,
    CapaReportResponse,
    CapaReportUpdate,
)
from app.schemas.effectiveness import EffectivenessResponse, EffectivenessUpdate

router = APIRouter(prefix="/capa", tags=["capa"])


@router.get(
    "/{incident_id}",
    summary="CAPA 보고서 상세",
    description=(
        "1 CAPA 조치 계획(시정·예방조치, 연계 원인 R*, 평가 계획), 2 실행 추적 및 이행 확인, "
        "3 유효성 평가 및 종결(요약). CAPA 분석 화면 값도 함께 준다: 조치의 도출 이유"
        "(`sections.plan.actions[].rationale`), 유사 사례(`similar_cases` — 종결 사건의 CA·PA, "
        "근본원인 6M이 겹치는 사건 먼저, 최대 5건), 문서 근거(`document_evidence` — SOP → KGMP, "
        "검색 문서·문서 위치·원문 발췌). CAPA 초안이 없으면 404."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_capa_report(
    incident_id: int, profile: CurrentProfileDep, service: CapaServiceDep
) -> CapaReportResponse:
    return await service.get(incident_id, profile)


@router.patch(
    "/{incident_id}",
    summary="CAPA 보고서 저장 (바꾼 칸만)",
    description=(
        "`plan_version`과 `actions[]`(조치 ID로 지정)의 바꿀 칸만 보낸다. 실제로 바뀐 칸만 "
        "저장한다. 조치 칸은 비워 둘 수 없다(422). 이 배치의 품질 담당자만, "
        "'CAPA 보고서 작성 중'에서만 저장할 수 있다."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def update_capa_report(
    incident_id: int,
    request: CapaReportUpdate,
    profile: CurrentProfileDep,
    service: CapaServiceDep,
) -> CapaReportResponse:
    return await service.update(incident_id, request, profile)


@router.post(
    "/{incident_id}/approve",
    summary="CAPA 보고서 작성 완료 (품질 담당자 승인)",
    description=(
        "조치가 1건 이상이고 조치 칸이 모두 채워져 있어야 한다(아니면 422와 `missing_fields`). "
        "계획 승인자·승인일을 기록하고 'CAPA 진행 중'(조치 수행 대기)으로 바꾸며, 공정 "
        "엔지니어에게 `CAPA 승인` 알림이 간다. 조치 수행 기록이 모두 들어오면 CAPA Agent가 "
        "유효성 평가를 시작한다. 이미 승인했으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_capa_report(
    incident_id: int, profile: CurrentProfileDep, service: CapaServiceDep
) -> CapaReportResponse:
    return await service.approve(incident_id, profile)


@router.post(
    "/{incident_id}/report/approve",
    summary="CAPA 보고서 승인 (유효성 평가가 끝난 뒤)",
    description=(
        "이 배치의 품질 담당자가 '완료보고서 작성 중'에서 한 번 승인한다. 조치를 시작하는 "
        "`POST /capa/{incident_id}/approve`와 다른 승인이다. 사건 상태는 그대로이고 승인 일시"
        "(`report_approved_at`)를 기록하며 공정 엔지니어에게 `CAPA 보고서 승인` 알림이 간다. "
        "승인해야 완료보고서를 승인할 수 있다. 이미 승인했으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_capa_final_report(
    incident_id: int, profile: CurrentProfileDep, service: CapaServiceDep
) -> CapaReportResponse:
    return await service.approve_report(incident_id, profile)


@router.get(
    "/{incident_id}/actions",
    summary="CAPA 조치 이행 기록 목록",
    description="조치마다 조치 정보, 이행 내역(후속 평가 배치 포함), 실행 증빙(줄 단위).",
    responses=report_docs.responses(report_docs.READ),
)
async def list_capa_actions(
    incident_id: int, profile: CurrentProfileDep, service: CapaServiceDep
) -> CapaActionListResponse:
    return await service.list_actions(incident_id)


@router.get(
    "/{incident_id}/actions/{action_id}",
    summary="CAPA 조치 이행 기록 (모달)",
    description="조치 ID(CA-R1-01, PA-R1-01) 한 건. 없는 조치면 404.",
    responses=report_docs.responses(report_docs.READ),
)
async def get_capa_action(
    incident_id: int, action_id: str, profile: CurrentProfileDep, service: CapaServiceDep
) -> CapaActionRecord:
    return await service.get_action(incident_id, action_id)


# ── 유효성 평가 ────────────────────────────────────────────────────────────────


@router.get(
    "/{incident_id}/effectiveness",
    summary="유효성 평가 보고서",
    description=(
        "조치 전후 수율 차트(일탈 전 배치 · 일탈 배치 · 조치 후 평가 배치), 적용한 시정조치, "
        "채택된 근본원인의 핵심 변수 카드(일탈 배치 값 → 조치 후 값, 합격 여부는 자동 판정 "
        "안 함), 근거 자료, 평가 칸(CAPA Agent 초안 → 품질 담당자 편집). 끝나지 않은 조치는 "
        "`pending_actions`. CAPA 초안이 없으면 404."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_effectiveness(
    incident_id: int, profile: CurrentProfileDep, service: EffectivenessServiceDep
) -> EffectivenessResponse:
    return await service.get(incident_id, profile)


@router.patch(
    "/{incident_id}/effectiveness",
    summary="유효성 평가 임시 저장",
    description=(
        "평가 근거 요약·평가 의견·종합 판정(효과적 | 미흡 | 추가 관찰) 중 바뀐 칸만 저장한다. "
        "이 배치의 품질 담당자만, 'CAPA 진행 중'에서만 저장할 수 있다."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def update_effectiveness(
    incident_id: int,
    request: EffectivenessUpdate,
    profile: CurrentProfileDep,
    service: EffectivenessServiceDep,
) -> EffectivenessResponse:
    return await service.update(incident_id, request, profile)


@router.post(
    "/{incident_id}/effectiveness/approve",
    summary="유효성 평가 승인 → 완료보고서 작성",
    description=(
        "끝나지 않은 조치가 있으면 409(`capa_actions_pending`), CAPA Agent가 평가를 작성 중이면 "
        "409(`capa_running`). 평가 의견·종합 판정이 비어 있으면 422와 `missing_fields`. 승인하면 "
        "'완료보고서 작성 중'이 되고 완료보고서 초안(CR-…)이 만들어진다. "
        "이미 승인했으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_effectiveness(
    incident_id: int, profile: CurrentProfileDep, service: EffectivenessServiceDep
) -> EffectivenessResponse:
    return await service.approve(incident_id, profile)
