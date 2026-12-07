from uuid import uuid4

import pytest
from httpx import AsyncClient
from itsdangerous import TimestampSigner
from sqlalchemy import delete, update

from app.db import Database
from app.models import ChatThread, People
from tests.db.accounts import PASSWORD, add_accounts, login

pytestmark = pytest.mark.anyio
AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


async def test_session_lifecycle(client: AsyncClient, database: Database) -> None:
    await add_accounts(database, 7, 8)
    assert (await client.get(f"{AUTH}/status")).json() == {"authenticated": False}
    for person_id in (7, 8):
        response = await client.post(
            f"{AUTH}/login", json={"login_id": f"user-{person_id}", "password": PASSWORD}
        )
        assert response.status_code == 204
        cookie = response.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "samesite=lax", "max-age=28800"))
        assert (await client.get(f"{AUTH}/status")).json() == {"authenticated": True}
        assert (await client.get(ME)).json() == {
            "person_id": person_id,
            "login_id": f"user-{person_id}",
            "person_name": f"사람{person_id}",
            "role": None,
            "department": None,
        }
    for _ in range(2):
        assert (await client.post(f"{AUTH}/logout")).status_code == 204
        assert (await client.get(ME)).status_code == 401


async def test_profile_has_department(client: AsyncClient, database: Database) -> None:
    await add_accounts(database, 7)
    async with database.transaction() as session:
        await session.execute(update(People).values(department="타정 공정팀"))
    await login(client, 7)
    assert (await client.get(ME)).json()["department"] == "타정 공정팀"


async def test_rejected_credentials(client: AsyncClient, database: Database) -> None:
    await add_accounts(database, 7)
    async with database.transaction() as session:
        session.add(People(person_id=8, login_id="incomplete"))
    errors = []
    for login_id in ("user-7", "incomplete", "unknown"):
        response = await client.post(
            f"{AUTH}/login", json={"login_id": login_id, "password": "wrong"}
        )
        assert response.status_code == 401
        errors.append(response.json())
    assert errors[0] == errors[1] == errors[2]
    invalid = await client.post(f"{AUTH}/login", json={"password": PASSWORD})
    assert invalid.status_code == 422
    assert PASSWORD not in invalid.text
    # 다른 API의 입력 오류와 같은 모양
    assert invalid.json()["detail"] == "입력값이 올바르지 않습니다: login_id"
    assert invalid.json()["errors"] == [
        {"loc": ["body", "login_id"], "type": "missing", "msg": "Field required"}
    ]


async def test_invalid_sessions(client: AsyncClient, database: Database, monkeypatch) -> None:
    await add_accounts(database, 7)
    await login(client, 7)
    with monkeypatch.context() as past:
        now = TimestampSigner.get_timestamp
        past.setattr(TimestampSigner, "get_timestamp", lambda self: now(self) + 28801)
        assert (await client.get(ME)).status_code == 401
    client.cookies.clear()
    client.cookies.set("session", "invalid")
    assert (await client.get(f"{AUTH}/status")).json() == {"authenticated": False}
    client.cookies.clear()
    await login(client, 7)
    async with database.transaction() as session:
        await session.execute(delete(People))
    assert (await client.get(f"{AUTH}/status")).json() == {"authenticated": False}
    assert (await client.get(ME)).status_code == 401


async def test_unverified_thread_owner(client: AsyncClient, database: Database) -> None:
    await add_accounts(database, 7)
    await login(client, 7)
    thread_id = uuid4()
    async with database.transaction() as session:
        session.add(ChatThread(thread_id=thread_id, user_id="7", title="기존 대화"))
    assert (await client.get(f"/api/v1/chat/threads/{thread_id}")).status_code == 404


async def test_protected_routes_require_login(client: AsyncClient) -> None:
    thread = f"/api/v1/chat/threads/{uuid4()}"
    for method, path, body in [
        ("GET", ME, None),
        ("POST", "/api/v1/chat/threads", {}),
        ("GET", thread, None),
        ("POST", thread + "/messages", {"message": "질문"}),
        ("GET", "/api/v1/notifications", None),
        ("GET", "/api/v1/notifications/events", None),
        ("GET", "/api/v1/notifications/unread-count", None),
        ("POST", "/api/v1/notifications/1/read", None),
        ("GET", "/api/v1/incidents", None),
        ("GET", "/api/v1/incidents/summary", None),
        ("GET", "/api/v1/incidents/1/lifecycle", None),
        ("GET", "/api/v1/incidents/1/report", None),
        ("PATCH", "/api/v1/incidents/1/report", {"version": "2021-01-01T00:00:00"}),
        ("POST", "/api/v1/incidents/1/approve", {"version": "2021-01-01T00:00:00"}),
        ("GET", "/api/v1/rca/1/report", None),
        ("PATCH", "/api/v1/rca/1/report", {"version": "2021-01-01T00:00:00", "fields": {}}),
        ("POST", "/api/v1/rca/1/report/submit", {"version": "2021-01-01T00:00:00"}),
        ("POST", "/api/v1/rca/1/report/approve", {"version": "2021-01-01T00:00:00"}),
        ("GET", "/api/v1/capa/1", None),
        ("PATCH", "/api/v1/capa/1", {"version": "2021-01-01T00:00:00"}),
        ("POST", "/api/v1/capa/1/approve", {"version": "2021-01-01T00:00:00"}),
        ("GET", "/api/v1/capa/1/actions", None),
        ("GET", "/api/v1/capa/1/actions/CA-R1-01", None),
        ("GET", "/api/v1/capa/1/effectiveness", None),
        ("PATCH", "/api/v1/capa/1/effectiveness", {"version": "2021-01-01T00:00:00"}),
        ("POST", "/api/v1/capa/1/effectiveness/approve", {"version": "2021-01-01T00:00:00"}),
        ("GET", "/api/v1/completion/1", None),
        ("PATCH", "/api/v1/completion/1", {"version": "2021-01-01T00:00:00"}),
        ("POST", "/api/v1/completion/1/approve", {"version": "2021-01-01T00:00:00"}),
    ]:
        response = await client.request(method, path, json=body)
        assert response.status_code == 401
        assert response.headers["content-type"].startswith("application/json")
