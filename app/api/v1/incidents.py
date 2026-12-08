"""보고서 관리 (수율 대시보드 배치 카드, 보고서 관리 목록·상단 카드).

목록·카드는 로그인한 사람이 담당(`incident_report.engineer_id` / `qa_id`)인 사건만 다룬다.
"""

from collections.abc import AsyncIterator
from typing import Annotated, Literal

from fastapi import APIRouter, Query, status
from fastapi.responses import StreamingResponse

from app.api import report_docs, sse
from app.api.deps import (
    CurrentProfileDep,
    IncidentReportServiceDep,
    IncidentServiceDep,
    IncidentWatchServiceDep,
    PersonIdDep,
)
from app.schemas.incident import (
    DisplayStatus,
    IncidentApproveResponse,
    IncidentLifecycleResponse,
    IncidentListEvent,
    IncidentListResponse,
    IncidentReportResponse,
    IncidentReportUpdate,
    IncidentSortKey,
    IncidentSummaryResponse,
)

router = APIRouter(prefix="/incidents", tags=["incidents"])

_SSE_RESPONSE = sse.response_doc(
    "SSE. `event: incidents` / `data: <IncidentListEvent JSON>`. 변화가 없으면 15초마다 `: ping`. "
    "10분이 지나면 닫히고, EventSource가 재연결하면 이벤트를 다시 1번 받는다."
)


@router.get(
    "",
    summary="보고서 관리 목록 (내가 담당한 배치)",
    description=(
        "내가 공정 엔지니어 또는 품질 담당자로 지정된 사건만 돌려준다. 행마다 지금 단계 담당자와 "
        "보고서 5종(발생·RCA·CAPA·유효성 평가·완료)의 문서 번호·상태 문구를 포함한다. "
        "화면에는 `display_status`(7개)를 보여 준다. 저장된 상태 `status`(9개)와 이름이 같아도 "
        "범위가 다를 수 있다.\n\n"
        "`display_status`·`status`·`incident_type`·`product_code`는 여러 번 줄 수 있다. "
        "`pending_only=true`면 내 역할이 처리해야 하는 상태만. 상태 조건을 같이 주면 모두 만족하는 "
        "사건만. `q`는 문서 번호(INC·RCA·CAPA·완료)와 배치 번호 검색. 알 수 없는 상태·유형은 422."
    ),
    responses=report_docs.responses((401, 422)),
)
async def list_incidents(
    profile: CurrentProfileDep,
    service: IncidentServiceDep,
    display_status: Annotated[
        list[DisplayStatus] | None, Query(description="화면의 진행 상태 7개 (여러 개)")
    ] = None,
    status: Annotated[list[str] | None, Query(description="저장된 진행 상태 9개 (여러 개)")] = None,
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
        display_statuses=display_status or (),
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
    "/events",
    summary="보고서 관리 목록 변경 구독 (SSE)",
    description=(
        "연결 직후(재연결 포함) 1번, 이후 내 목록이 바뀔 때마다 `incidents` 이벤트를 보낸다. "
        "사건 생성·삭제와 상태·담당자·문서 등 목록에 보이는 값의 변경이 모두 해당한다. "
        "이벤트에는 내용이 없다. 받을 때마다 `GET /incidents`와 `GET /incidents/summary`를 "
        "다시 조회한다."
    ),
    response_class=StreamingResponse,
    responses={**_SSE_RESPONSE, **report_docs.responses((401,))},
)
async def stream_incidents(
    person_id: PersonIdDep, service: IncidentWatchServiceDep
) -> StreamingResponse:
    return sse.sse_response(_incident_sse(await service.watch(person_id)))


async def _incident_sse(events: AsyncIterator[IncidentListEvent | None]) -> AsyncIterator[str]:
    yield sse.retry()
    async for event in events:
        yield sse.PING if event is None else sse.event(event.type, event)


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


# ── 발생보고서 ──────────────────────────────────────────────────────────────────


@router.get(
    "/{incident_id}/report",
    summary="발생보고서 상세",
    description=(
        "5개 절(기본정보, 발생 및 수율 상세, 수율 산정 기준 및 판정, 제품 품질 영향 평가, "
        "초기 조치)과 절마다 `filled`(채움/확인 필요). `can_edit`·`can_approve`는 "
        "이 배치를 맡은 공정 엔지니어에게만 true. "
        "승인 뒤 RCA가 실패했으면 `can_approve`가 다시 true가 된다(승인을 다시 호출해 재분석)."
    ),
    responses=report_docs.responses(report_docs.READ),
)
async def get_incident_report(
    incident_id: int, profile: CurrentProfileDep, service: IncidentReportServiceDep
) -> IncidentReportResponse:
    return await service.get(incident_id, profile)


@router.patch(
    "/{incident_id}/report",
    summary="발생보고서 저장 (바꾼 칸만)",
    description=(
        "보낸 칸 중 값이 실제로 달라진 칸만 저장한다. `losses`를 보내면 손실 내역 "
        "전체를 바꾼다. 이 배치를 맡은 공정 엔지니어만, '발생보고서 작성 중·확인 중'에서만 "
        "저장할 수 있다."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def update_incident_report(
    incident_id: int,
    request: IncidentReportUpdate,
    profile: CurrentProfileDep,
    service: IncidentReportServiceDep,
) -> IncidentReportResponse:
    return await service.update(incident_id, request, profile)


@router.post(
    "/{incident_id}/approve",
    status_code=status.HTTP_202_ACCEPTED,
    summary="발생보고서 승인 → RCA 자동 시작",
    description=(
        "필수 칸(보고 일시, 관할 부서, 보고자, 초기 조치 내용·시작 일시·담당자, 제품 처분 상태)이 "
        "비어 있으면 422와 `missing_fields`. 승인하면 'RCA 진행 중'으로 바뀌고 RCA Agent를 "
        "백그라운드로 시작한다(진행은 `GET /rca/{incident_id}/events`). RCA 시작이 실패해도 "
        "승인은 유지되고 `rca_error`에 사유가 담긴다.\n\n"
        "202는 RCA를 시작했다는 뜻이고 분석 실패는 RCA 진행의 `run.status`(`failed`·`cancelled`)로 "
        "알 수 있다. 이때 **같은 요청을 다시 보내면** 승인은 그대로 두고 RCA만 다시 시작한다(202). "
        "RCA가 실행 중이면 409(`code: rca_running`), "
        "분석이 끝났으면 409."
    ),
    responses=report_docs.responses(report_docs.WRITE),
)
async def approve_incident_report(
    incident_id: int, profile: CurrentProfileDep, service: IncidentReportServiceDep
) -> IncidentApproveResponse:
    return await service.approve(incident_id, profile)
