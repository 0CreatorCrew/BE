from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import AgentRegistry, agent_registry
from app.core.config import Settings, get_settings
from app.core.tracing import tracing
from app.db import Database, database
from app.repositories.health_repository import HealthRepository
from app.repositories.product_repository import ProductRepository
from app.services.agent_service import AgentService
from app.services.health_service import HealthService
from app.services.product_service import ProductService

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


# --- Auth -------------------------------------------------------------------


async def get_authenticated_user_id() -> str | None:
    """인증된 서비스 사용자 ID. JWT 도입 시 이 함수만 토큰의 sub를 반환하도록 바꾼다."""
    return None


AuthenticatedUserIdDep = Annotated[str | None, Depends(get_authenticated_user_id)]


# --- Agents -----------------------------------------------------------------


async def get_agent_registry() -> AgentRegistry:
    return agent_registry


AgentRegistryDep = Annotated[AgentRegistry, Depends(get_agent_registry)]


async def get_agent_service(registry: AgentRegistryDep, settings: SettingsDep) -> AgentService:
    # LangSmith는 tracing_callbacks로 연결된다. 다른 트레이서(Langfuse 등)는 callbacks=[...]로 추가.
    return AgentService(registry, settings, tracing_callbacks=tracing.callbacks)


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]
