"""보고서 관리 (수율 대시보드 배치 카드, 보고서 관리 목록·상단 카드).

목록·카드는 로그인한 사람이 담당(`incident_report.engineer_id` / `qa_id`)인 사건만 다룬다.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.api import report_docs
from app.api.deps import CurrentProfileDep, IncidentServiceDep
from app.schemas.incident import (
    IncidentLifecycleResponse,
    IncidentListResponse,
    IncidentSortKey,
    IncidentSummaryResponse,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get(
    "",
    summary="보고서 관리 목록 (내가 담당한 배치)",
    description=(
        "내가 공정 엔지니어 또는 품질 담당자로 지정된 사건만 돌려준다. 행마다 지금 단계 담당자와 "
        "보고서 5종(발생·RCA·CAPA·유효성 평가·완료)의 문서 번호·상태 문구를 포함한다. "
        "`status`·`incident_type`·`product_code`는 여러 번 줄 수 있다. `pending_only=true`면 "
        "내 역할이 처리해야 하는 상태만. `q`는 문서 번호(INC·RCA·CAPA·완료)와 배치 번호 검색. "
        "알 수 없는 상태·유형은 422."
    ),
    responses=report_docs.responses((401, 422)),
)
async def list_incidents(
    profile: CurrentProfileDep,
    service: IncidentServiceDep,
    status: Annotated[list[str] | None, Query(description="진행 상태 (여러 개)")] = None,
    incident_type: Annotated[
        list[str] | None, Query(description="수율 이상 | 수율 일탈 (여러 개)")
    ] = None,
    product_code: Annotated[list[str] | None, Query(description="제품 코드 (여러 개)")] = None,
    pending_only: Annotated[bool, Query(description="내가 처리해야 하는 사건만")] = False,
    q: Annotated[str | None, Query(max_length=100, description="문서 번호·배치 번호")] = None,
    sort: Annotated[IncidentSortKey, Query()] = "updated_at",
    order: Annotated[Literal["asc", "desc"], Query()] = "desc",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    return await service.list_incidents(
        profile,
        statuses=status or (),
        incident_types=incident_type or (),
        product_codes=product_code or (),
        pending_only=pending_only,
        q=q,
        sort=sort,
        descending=order == "desc",
        limit=limit,
        offset=offset,
    )


@router.get(
    "/summary",
    summary="보고서 관리 상단 카드 (역할별 처리 대기 / 전체)",
    description=(
        "공정 엔지니어: 발생보고서 확인, RCA 보고서 작성. 품질 담당자: RCA 보고서 검토 대기, "
        "CAPA 보고서 작성 대기, 완료 보고서 작성 대기. 다른 역할은 카드 없음."
    ),
    responses=report_docs.responses((401,)),
)
async def get_incident_summary(
    profile: CurrentProfileDep, service: IncidentServiceDep
) -> IncidentSummaryResponse:
    return await service.summary(profile)


@router.get(
    "/{incident_id}/lifecycle",
    summary="배치 라이프사이클 (일탈 발생 → RCA → CAPA → 일탈 완료)",
    description=(
        "대시보드 배치 카드의 단계, 보고서별 상태, CAPA 조치(시정·예방) 요약과 "
        "유효성 평가 가능 여부(모든 조치 완료)."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_incident_lifecycle(
    incident_id: int, profile: CurrentProfileDep, service: IncidentServiceDep
) -> IncidentLifecycleResponse:
    return await service.lifecycle(incident_id)
