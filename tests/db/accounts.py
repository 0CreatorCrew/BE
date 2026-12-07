from functools import cache
from secrets import token_urlsafe

from argon2 import PasswordHasher
from httpx import AsyncClient

from app.db import Database
from app.models import People

PASSWORD = token_urlsafe(24)


@cache
def password_hash() -> str:
    return PasswordHasher().hash(PASSWORD)


async def add_accounts(db: Database, *person_ids: int, role: str | None = None) -> None:
    async with db.transaction() as session:
        session.add_all(
            People(
                person_id=i,
                login_id=f"user-{i}",
                person_name=f"사람{i}",
                role=role,
                pwd_hash=password_hash(),
            )
            for i in person_ids
        )


async def login(client: AsyncClient, person_id: int) -> None:
    response = await client.post(
        "/api/v1/auth/login", json={"login_id": f"user-{person_id}", "password": PASSWORD}
    )
    assert response.status_code == 204, response.text
