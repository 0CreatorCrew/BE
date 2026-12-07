"""오류 응답 본문 (app/api/errors.py). DB 불필요."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, SecretStr

from app.api.errors import register_exception_handlers
from app.core.exceptions import RcaConflictError, ReportIncompleteError
from app.main import app as main_app

pytestmark = pytest.mark.anyio


class _Body(BaseModel):
    login_id: str
    password: SecretStr


@pytest.fixture
async def errors_client():
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/body")
    async def body(payload: _Body, limit: int = 1) -> None: ...

    @app.get("/incomplete")
    async def incomplete() -> None:
        raise ReportIncompleteError(["incident_content"])

    @app.get("/conflict")
    async def conflict() -> None:
        raise RcaConflictError("이미 RCA 분석이 진행 중입니다.", code="rca_running")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_validation_error_lists_fields_without_input(errors_client: AsyncClient) -> None:
    response = await errors_client.post(
        "/body", params={"limit": "abc"}, json={"password": ["hunter2"]}
    )

    assert response.status_code == 422
    body = response.json()
    assert body["detail"] == "입력값이 올바르지 않습니다: limit, login_id, password"
    assert [e["loc"] for e in body["errors"]] == [
        ["query", "limit"],
        ["body", "login_id"],
        ["body", "password"],
    ]
    assert all(set(e) == {"loc", "type", "msg"} for e in body["errors"])
    assert "hunter2" not in response.text


async def test_invalid_json_body(errors_client: AsyncClient) -> None:
    response = await errors_client.post(
        "/body",
        content='{"password": "hunter2"',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "요청 본문이 올바른 JSON이 아닙니다."
    assert "hunter2" not in response.text


async def test_app_error_adds_only_its_own_fields(errors_client: AsyncClient) -> None:
    incomplete = await errors_client.get("/incomplete")
    assert incomplete.status_code == 422
    assert incomplete.json() == {
        "detail": "필수 칸이 비어 있습니다: incident_content",
        "missing_fields": ["incident_content"],
    }

    conflict = await errors_client.get("/conflict")
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "이미 RCA 분석이 진행 중입니다.", "code": "rca_running"}


def test_openapi_uses_error_response_for_422() -> None:
    schema = main_app.openapi()
    assert "HTTPValidationError" not in schema["components"]["schemas"]
    for path, operations in schema["paths"].items():
        for method, operation in operations.items():
            response = operation["responses"].get("422")
            if response is not None:
                ref = response["content"]["application/json"]["schema"]["$ref"]
                assert ref.endswith("/ErrorResponse"), (method, path)
