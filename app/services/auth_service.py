from functools import cache
from secrets import token_urlsafe

import anyio
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.exceptions import AuthenticationError
from app.repositories.people_repository import PeopleRepository
from app.schemas.auth import LoginRequest, UserProfile

_hasher = PasswordHasher()
# Argon2id 검증 하나당 64 MiB를 사용한다.
_verification_limit = anyio.CapacityLimiter(2)


@cache
def _dummy_hash() -> str:
    return _hasher.hash(token_urlsafe(32))


def _verify(encoded: str | None, password: str) -> bool:
    try:
        return _hasher.verify(encoded or _dummy_hash(), password)
    except (VerificationError, InvalidHashError):
        return False


class AuthService:
    def __init__(self, people: PeopleRepository) -> None:
        self._people = people

    async def login(self, credentials: LoginRequest) -> int:
        person = await self._people.by_login_id(credentials.login_id)
        encoded = person.pwd_hash if person else None
        valid = await anyio.to_thread.run_sync(
            _verify, encoded, credentials.password.get_secret_value(), limiter=_verification_limit
        )
        if not valid or not encoded or person is None:
            raise AuthenticationError("로그인 ID 또는 비밀번호가 올바르지 않습니다.")
        return person.person_id

    async def profile(self, person_id: int) -> UserProfile | None:
        person = await self._people.by_id(person_id)
        if person is None or not person.login_id or not person.pwd_hash:
            return None
        return UserProfile.model_validate(person)
