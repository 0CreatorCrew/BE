from fastapi import APIRouter

from app.api.v1 import (
    agents,
    auth,
    batches,
    campaigns,
    capa,
    capa_agent,
    chat,
    completion,
    incidents,
    notifications,
    products,
    rca,
)

api_router = APIRouter()

# 도메인 라우터는 여기서 등록한다.
api_router.include_router(auth.router)
api_router.include_router(agents.router)
api_router.include_router(batches.router)
api_router.include_router(campaigns.router)
api_router.include_router(capa.router)
api_router.include_router(capa_agent.router)
api_router.include_router(chat.router)
api_router.include_router(completion.router)
api_router.include_router(incidents.router)
api_router.include_router(notifications.router)
api_router.include_router(products.router)
api_router.include_router(rca.router)
