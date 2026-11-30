from fastapi import APIRouter

api_router = APIRouter()

# 도메인 라우터는 여기서 등록한다.
# ex) api_router.include_router(users.router, prefix="/users", tags=["users"])
