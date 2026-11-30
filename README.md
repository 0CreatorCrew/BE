# CreatorCrew BE

FastAPI 기반 백엔드 서버 (Layered Architecture)

## Requirements

- [uv](https://docs.astral.sh/uv/) (Python 3.12는 uv가 `.python-version` 기준으로 자동 설치)

## Getting Started

```bash
# 1. 의존성 설치 (.venv 생성)
uv sync

# 2. 환경변수 설정
cp .env.example .env

# 3. 개발 서버 실행
uv run uvicorn app.main:app --reload
```

- Health check: http://localhost:8000/health
- API docs (Swagger): http://localhost:8000/docs

## Test / Lint

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

## 의존성 추가

```bash
uv add <package>          # 런타임
uv add --dev <package>    # 개발용
```

`pyproject.toml`과 `uv.lock`을 함께 커밋합니다.

## Project Structure

```
app/
├── main.py           # FastAPI 앱 생성 (create_app), 라우터 등록, lifespan
├── core/             # 설정(config.py, .env 로드) 등 공통 인프라
├── api/              # [Presentation] 라우터, 의존성(deps.py)
│   ├── health.py     # GET /health
│   └── v1/router.py  # /api/v1 하위 도메인 라우터 등록
├── services/         # [Business] 도메인 로직
├── repositories/     # [Data Access] DB 쿼리
├── models/           # ORM 모델
├── schemas/          # Pydantic 요청/응답 DTO
└── db/               # DB engine / session
tests/
```

요청 흐름: `api` → `services` → `repositories` → `db/models`

> DB(PostgreSQL RDS)는 아직 연동되지 않았습니다. 연동 시 `.env`의 `POSTGRES_*` 값을 채우고 `app/db/`에 engine/session을 추가합니다.
