from typing import Annotated

from fastapi import Depends

from app.agents import AgentRegistry, agent_registry
from app.core.config import Settings, get_settings
from app.services.agent_service import AgentService
from app.services.health_service import HealthService

SettingsDep = Annotated[Settings, Depends(get_settings)]


async def get_health_service(settings: SettingsDep) -> HealthService:
    return HealthService(settings)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


async def get_agent_registry() -> AgentRegistry:
    return agent_registry


AgentRegistryDep = Annotated[AgentRegistry, Depends(get_agent_registry)]


async def get_agent_service(registry: AgentRegistryDep, settings: SettingsDep) -> AgentService:
    return AgentService(registry, settings)


AgentServiceDep = Annotated[AgentService, Depends(get_agent_service)]

# TODO: DB 연동 시 get_db_session() 의존성 추가
