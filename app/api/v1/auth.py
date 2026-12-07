from fastapi import APIRouter, Request, status

from app.api.deps import AuthServiceDep, CurrentProfileDep, OptionalProfileDep
from app.schemas.auth import LoginRequest, LoginStatus, UserProfile
from app.schemas.error import ErrorResponse

router = APIRouter(tags=["사용자"])


@router.post(
    "/auth/login",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="로그인 (세션 쿠키 발급)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {
            "model": ErrorResponse,
            "description": "로그인 ID 또는 비밀번호가 틀림",
        }
    },
)
async def login(credentials: LoginRequest, request: Request, service: AuthServiceDep) -> None:
    person_id = await service.login(credentials)
    request.session.clear()
    request.session["person_id"] = person_id


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT, summary="로그아웃")
async def logout(request: Request) -> None:
    request.session.clear()


@router.get("/auth/status", summary="로그인 여부 (401을 내지 않음)")
async def login_status(profile: OptionalProfileDep) -> LoginStatus:
    return LoginStatus(authenticated=profile is not None)


@router.get(
    "/users/me",
    summary="내 정보 (사용자 칸)",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse, "description": "로그인 필요"}
    },
)
async def my_profile(profile: CurrentProfileDep) -> UserProfile:
    return profile
