from fastapi import APIRouter, Request, status

from app.api.deps import AuthServiceDep, CurrentProfileDep, OptionalProfileDep
from app.schemas.auth import LoginRequest, LoginStatus, UserProfile

router = APIRouter(tags=["사용자"])


@router.post("/auth/login", status_code=status.HTTP_204_NO_CONTENT)
async def login(credentials: LoginRequest, request: Request, service: AuthServiceDep) -> None:
    person_id = await service.login(credentials)
    request.session.clear()
    request.session["person_id"] = person_id


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request) -> None:
    request.session.clear()


@router.get("/auth/status")
async def login_status(profile: OptionalProfileDep) -> LoginStatus:
    return LoginStatus(authenticated=profile is not None)


@router.get("/users/me")
async def my_profile(profile: CurrentProfileDep) -> UserProfile:
    return profile
