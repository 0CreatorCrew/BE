from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import AgentRegistry, agent_registry
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError
from app.core.tracing import tracing
from app.db import Database, database
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.batch_repository import BatchRepository
from app.repositories.campaign_repository import CampaignRepository
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.chat_thread_repository import ChatThreadRepository
from app.repositories.health_repository import HealthRepository
from app.repositories.incident_repository import IncidentRepository
from app.repositories.notification_repository import NotificationRepository
from app.repositories.people_repository import PeopleRepository
from app.repositories.product_repository import ProductRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.auth import UserProfile
from app.services.agent_service import AgentService
from app.services.auth_service import AuthService
from app.services.batch_service import BatchService
from app.services.campaign_service import CampaignService
from app.services.capa_agent_service import CapaAgentService
from app.services.capa_service import CapaService
from app.services.chat_service import ChatService
from app.services.completion_service import CompletionService
from app.services.demo_service import DemoService
from app.services.effectiveness_service import EffectivenessService
from app.services.health_service import HealthService
from app.services.incident_report_service import IncidentReportService
from app.services.incident_service import IncidentService
from app.services.incident_watch_service import IncidentWatchService
from app.services.investigation_context_service import InvestigationContextService
from app.services.notification_service import NotificationService
from app.services.product_service import ProductService
from app.services.rca_report_service import RcaReportService
from app.services.rca_service import RcaService

SettingsDep = Annotated[Settings, Depends(get_settings)]


# --- Database ---------------------------------------------------------------


async def get_database() -> Database:
    return database


DatabaseDep = Annotated[Database, Depends(get_database)]


async def get_db_session(db: DatabaseDep) -> AsyncIterator[AsyncSession]:
    """요청 단위 세션/트랜잭션. DB 미설정이면 DatabaseNotConfiguredError(503)."""
    async for session in db.session():
        yield session


DbSessionDep = Annotated[AsyncSession, Depends(get_db_session)]

# 스트리밍(SSE) 라우트용: 엔드포인트 함수가 끝날 때(응답 스트림 시작 전) 커밋·종료되는 세션.
# 기본 DbSessionDep는 응답 전송이 끝난 뒤 정리되므로 LLM 스트리밍 내내 트랜잭션이 열려 있게 된다.
FunctionDbSessionDep = Annotated[AsyncSession, Depends(get_db_session, scope="function")]


async def get_optional_db_session(db: DatabaseDep) -> AsyncIterator[AsyncSession | None]:
    if not db.configured:
        yield None
        return
    async for session in db.session():
        yield session


# --- Health -----------------------------------------------------------------


async def get_health_service(
    settings: SettingsDep,
    session: Annotated[AsyncSession | None, Depends(get_optional_db_session)],
) -> HealthService:
    repository = HealthRepository(session) if session is not None else None
    return HealthService(settings, repository)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


# --- Products ---------------------------------------------------------------


async def get_product_service(session: DbSessionDep) -> ProductService:
    return ProductService(ProductRepository(session))


ProductServiceDep = Annotated[ProductService, Depends(get_product_service)]


# --- Batches (수율 대시보드 배치 카드) --------------------------------------------


async def get_batch_service(session: DbSessionDep) -> BatchService:
    return BatchService(BatchRepository(session), BatchAnalysisRepository(session))


BatchServiceDep = Annotated[BatchService, Depends(get_batch_service)]


# --- Campaigns (수율 대시보드) ------------------------------------------------


async def get_campaign_service(session: DbSessionDep) -> CampaignService:
    return CampaignService(CampaignRepository(session))


CampaignServiceDep = Annotated[CampaignService, Depends(get_campaign_service)]


# --- Auth -------------------------------------------------------------------


async def get_auth_service(session: FunctionDbSessionDep) -> AuthService:
    return AuthService(PeopleRepository(session))


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


async def get_session_profile(request: Request, db: DatabaseDep) -> UserProfile | None:
    person_id = request.session.get("person_id")
    if person_id is None:
        return None
    async with db.transaction() as session:
        profile = await AuthService(PeopleRepository(session)).profile(person_id)
    if profile is None:
        request.session.clear()
    return profile


OptionalProfileDep = Annotated[UserProfile | None, Depends(get_session_profile)]


async def require_profile(profile: OptionalProfileDep) -> UserProfile:
    if profile is None:
        raise AuthenticationError("로그인이 필요합니다.")
    return profile


CurrentProfileDep = Annotated[UserProfile, Depends(require_profile)]


async def get_person_id(profile: CurrentProfileDep) -> int:
    return profile.person_id


PersonIdDep = Annotated[int, Depends(get_person_id)]


async def get_authenticated_user_id(profile: OptionalProfileDep) -> str | None:
    return str(profile.person_id) if profile else None


AuthenticatedUserIdDep = Annotated[str | None, Depends(get_authenticated_user_id)]


# --- Agents -----------------------------------------------------------------


async def get_agent_registry() -> AgentRegistry:
    return agent_registry


AgentRegistryDep = Annotated[AgentRegistry, Depends(get_agent_registry)]


async def get_agent_service(registry: AgentRegistryDep, settings: SettingsDep) -> AgentService:
    # LangSmith는 tracing_callbacks로 연결된다. 다른 트레이서(Langfuse 등)는 callbacks=[...]로 추가.
    return AgentService(registry, settings, tracing_callbacks=tracing.callbacks)


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]


# --- RCA --------------------------------------------------------------------


def _investigation_context_service(session: AsyncSession) -> InvestigationContextService:
    return InvestigationContextService(BatchAnalysisRepository(session))


async def get_rca_service(
    db: DatabaseDep, agent_service: AgentServiceDep, settings: SettingsDep
) -> RcaService:
    """RCA는 요청 단위 세션 대신 단계마다 짧은 트랜잭션을 연다 (백그라운드 실행)."""
    return RcaService(
        db,
        agent_service,
        settings,
        repository_factory=RcaRepository,
        context_service_factory=_investigation_context_service,
    )


RcaServiceDep = Annotated[RcaService, Depends(get_rca_service)]


# --- CAPA -------------------------------------------------------------------


def build_capa_agent_service(
    db: Database, agent_service: AgentService, settings: Settings
) -> CapaAgentService:
    """요청 밖(lifespan의 조치 완료 감지)에서도 같은 조립을 쓴다."""
    return CapaAgentService(
        db,
        agent_service,
        settings,
        repository_factory=CapaAgentRepository,
        rca_repository_factory=RcaRepository,
        context_service_factory=_investigation_context_service,
    )


async def get_capa_agent_service(
    db: DatabaseDep, agent_service: AgentServiceDep, settings: SettingsDep
) -> CapaAgentService:
    """CAPA도 RCA처럼 요청 단위 세션 대신 단계마다 짧은 트랜잭션을 연다 (백그라운드 작성)."""
    return build_capa_agent_service(db, agent_service, settings)


CapaAgentServiceDep = Annotated[CapaAgentService, Depends(get_capa_agent_service)]


# --- Chat (물어보기) ----------------------------------------------------------


async def get_chat_service(
    session: FunctionDbSessionDep, agent_service: AgentServiceDep, settings: SettingsDep
) -> ChatService:
    """컨텍스트 적재(prepare)까지만 세션을 쓴다. 스트림은 DB 없이 돈다."""
    return ChatService(
        _investigation_context_service(session),
        ChatThreadRepository(session),
        agent_service,
        settings,
        incidents=IncidentRepository(session),
    )


ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]


# --- Notifications (알림) -------------------------------------------------------


async def get_notification_service(db: DatabaseDep, settings: SettingsDep) -> NotificationService:
    """호출마다 짧은 트랜잭션을 연다 (SSE 폴링이 요청 내내 세션을 붙잡지 않도록)."""
    return NotificationService(db, settings, repository_factory=NotificationRepository)


NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]


# --- Reports (보고서 관리) ------------------------------------------------------


async def get_incident_service(session: DbSessionDep) -> IncidentService:
    return IncidentService(IncidentRepository(session))


IncidentServiceDep = Annotated[IncidentService, Depends(get_incident_service)]


async def get_incident_watch_service(
    db: DatabaseDep, settings: SettingsDep
) -> IncidentWatchService:
    """SSE 폴링이 요청 내내 세션을 붙잡지 않도록 확인할 때마다 짧은 트랜잭션을 연다."""
    return IncidentWatchService(db, settings)


IncidentWatchServiceDep = Annotated[IncidentWatchService, Depends(get_incident_watch_service)]


async def get_incident_report_service(
    db: DatabaseDep, rca_service: RcaServiceDep
) -> IncidentReportService:
    """승인이 커밋된 뒤 RCA를 시작하므로 요청 단위 세션 대신 짧은 트랜잭션을 연다."""
    return IncidentReportService(db, rca_service)


IncidentReportServiceDep = Annotated[IncidentReportService, Depends(get_incident_report_service)]


async def get_rca_report_service(db: DatabaseDep, capa: CapaAgentServiceDep) -> RcaReportService:
    """RCA 보고서 승인이 커밋되면 CAPA Agent를 자동으로 시작한다."""
    return RcaReportService(db, on_approved=capa.start_after_approval)


RcaReportServiceDep = Annotated[RcaReportService, Depends(get_rca_report_service)]


async def get_capa_service(
    db: DatabaseDep, settings: SettingsDep, capa: CapaAgentServiceDep
) -> CapaService:
    """시연 환경(local·dev)에서는 851 사건의 CAPA 보고서 승인이 커밋되면 852를 적재한다."""
    if settings.APP_ENV == "prod":
        return CapaService(db)
    return CapaService(db, on_approved=DemoService(db, capa).load_after_capa_approval)


CapaServiceDep = Annotated[CapaService, Depends(get_capa_service)]


async def get_effectiveness_service(db: DatabaseDep, settings: SettingsDep) -> EffectivenessService:
    return EffectivenessService(
        db,
        context_service_factory=_investigation_context_service,
        capa_run_timeout_seconds=settings.CAPA_RUN_TIMEOUT_SECONDS,
    )


EffectivenessServiceDep = Annotated[EffectivenessService, Depends(get_effectiveness_service)]


async def get_completion_service(db: DatabaseDep) -> CompletionService:
    return CompletionService(db)


CompletionServiceDep = Annotated[CompletionService, Depends(get_completion_service)]


# --- Demo (라이브 시연) -----------------------------------------------------------


async def get_demo_service(db: DatabaseDep, capa: CapaAgentServiceDep) -> DemoService:
    return DemoService(db, capa)


DemoServiceDep = Annotated[DemoService, Depends(get_demo_service)]
