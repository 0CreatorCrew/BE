# CreatorCrew BE

FastAPI 기반 백엔드 서버 (Layered Architecture) + LangGraph 에이전트 서비스 골격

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

LLM을 쓰려면 `.env`에 `OPENAI_API_KEY`를 설정합니다. 키가 없어도 서버는 기동됩니다.

## Agent API

[agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit) 구조를 차용한 에이전트 실행 API입니다. 아직 등록된 에이전트는 없습니다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/agents` | 등록된 에이전트, 사용 가능한 모델, 기본 모델 |
| POST | `/api/v1/agents/{agent_id}/invoke` | 실행 후 최종 메시지 반환 |
| POST | `/api/v1/agents/{agent_id}/stream` | SSE 스트리밍 (`data: {...}` … `data: [DONE]`) |

요청 본문: `{"message": "...", "thread_id": "...(선택)", "model": "gpt-6-luna(선택)", "agent_config": {}}`
같은 `thread_id`로 요청하면 대화가 이어집니다. 대화 메모리는 현재 in-memory(`AGENT_MEMORY_BACKEND=memory`)라 재시작 시 사라집니다.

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
├── core/             # 설정(config.py), 예외, LLM 팩토리(llm.py)
├── api/              # [Presentation] 라우터, 의존성(deps.py), 예외→HTTP 매핑(errors.py)
│   ├── health.py     # GET /health
│   └── v1/
│       ├── router.py # /api/v1 하위 도메인 라우터 등록
│       └── agents.py # /api/v1/agents
├── services/         # [Business] 도메인 로직 (agent_service.py)
├── agents/           # [Agent] LangGraph 레지스트리, 대화 메모리, 메시지 변환
├── repositories/     # [Data Access] DB 쿼리
├── models/           # ORM 모델
├── schemas/          # Pydantic 요청/응답 DTO
└── db/               # DB engine / session
tests/
```

요청 흐름: `api` → `services` → `repositories` → `db/models` / `services` → `agents`

새 에이전트 추가 방법은 [AGENTS.md](AGENTS.md#agents--langgraph) 참고.

> DB(PostgreSQL RDS)는 아직 연동되지 않았습니다. 연동 시 `.env`의 `POSTGRES_*` 값을 채우고 `app/db/`에 engine/session을, `app/agents/memory.py`에 Postgres checkpointer/store를 추가합니다 (드라이버는 psycopg v3로 통일).
