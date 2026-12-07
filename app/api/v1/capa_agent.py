"""CAPA Agent 다시 시작 (`POST /capa/{incident_id}`).

조회·저장·승인(`GET/PATCH /capa/{incident_id}` 등)은 `app/api/v1/capa.py`. 같은 prefix를 쓰고
메서드가 달라 겹치지 않는다. CAPA Agent는 RCA 보고서 승인 뒤, 그리고 조치가 모두 완료된 뒤
자동으로 돈다. 이 API는 자동 시작이 실패했을 때 다시 돌린다.
"""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, status

from app.api.deps import CapaAgentServiceDep, CurrentProfileDep, get_person_id
from app.schemas.capa_review import CapaRunAccepted, CapaStartRequest
from app.schemas.error import ErrorResponse

# 로그인이 필요하고, 이 배치의 품질 담당자(incident_report.qa_id)만 할 수 있다 (보고서 화면과
# 같은 규칙).
router = APIRouter(
    prefix="/capa",
    tags=["capa"],
    dependencies=[Depends(get_person_id)],
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "이 서버에서 쓸 수 없는 모델 (키 미설정)",
        },
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인이 필요함"},
        status.HTTP_403_FORBIDDEN: {
            "model": ErrorResponse,
            "description": "이 배치의 품질 담당자가 아님",
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "발생보고서·RCA 보고서가 없음",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "지금 할 수 없음 (상태가 다름, 이미 실행 중, 할 일 없음)",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "model": ErrorResponse,
            "description": "채택 원인이 없음 / 필드 검증 오류 (목록에 없는 모델 등)",
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ErrorResponse,
            "description": "DB 미설정·장애",
        },
    },
)


@router.post(
    "/{incident_id}",
    status_code=status.HTTP_202_ACCEPTED,
    summary="CAPA Agent 다시 시작 (자동 시작이 실패했을 때)",
    description=(
        "`CAPA 보고서 작성 중`: 남은 초안·평가 계획을 쓰고 CAPA 보고서"
        "(`capa_plan`·`capa_action`)를 만든다. 담당자 = 공정 엔지니어, 부서 = 발생보고서 부서, "
        "기한 = 오늘 + 30일, 합격기준 = Agent 제안이며 `PATCH /capa/{incident_id}`로 고친다. "
        "`CAPA 진행 중`: 조치가 모두 완료됐으면 유효성 평가를 쓴다. 작성은 백그라운드라 "
        "결과는 `GET /capa/{incident_id}`·`…/effectiveness`로 본다. "
        "쓸 안 없이 보고서만 만들었으면 `run`은 null."
    ),
)
async def restart_capa_agent(
    incident_id: int,
    service: CapaAgentServiceDep,
    profile: CurrentProfileDep,
    request: Annotated[CapaStartRequest | None, Body()] = None,
) -> CapaRunAccepted:
    model = request.model if request is not None else None
    return await service.start_auto(incident_id, profile, model)
