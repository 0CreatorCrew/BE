# 제약 공정 수율 일탈 분석·관리 AI 서비스 · BE

![python](https://img.shields.io/badge/python-3.12-blue)
![fastapi](https://img.shields.io/badge/FastAPI-009688)
![langgraph](https://img.shields.io/badge/LangGraph-OpenAI-1C3C3C)
![postgresql](https://img.shields.io/badge/PostgreSQL-18-4169E1)
![qdrant](https://img.shields.io/badge/Qdrant-dense-DC244C)

타정 수율 일탈이 감지되면 발생보고서, 근본원인 분석(RCA), 시정·예방조치(CAPA), 유효성 평가, 완료보고서까지 이어지는 업무를 처리하는 API 서버입니다. 보고서 초안은 Agent가 쓰고, 승인은 공정 엔지니어와 품질 담당자가 합니다.

## 배경

수율 일탈 하나를 종결하려면 보고서 5종을 순서대로 쓰고 승인받아야 합니다. 원인을 찾을 때는 배치 기록과 과거 배치를 비교해야 하고, 조치를 세울 때는 KGMP와 사내 SOP를 근거로 대야 합니다. 이 서버는 감지부터 종결까지의 상태를 한곳에서 관리합니다. 분석과 초안은 Agent가 쓰고, 담당자는 그것을 검토해 승인합니다. Agent가 단 근거는 서버가 실제 도구 호출 결과와 대조합니다.

### 전체 프로젝트에서의 위치

| 저장소 | 맡은 일 |
|---|---|
| [AI](https://github.com/0CreatorCrew/AI) | 근거 문서(KGMP·SOP) Qdrant 적재, CAPA 검토 노트북 |
| **BE (이 저장소)** | **일탈·RCA·CAPA 업무 API와 Agent, 알림, 물어보기** |
| [FE](https://github.com/0CreatorCrew/FE) | 수율 대시보드와 보고서 검토 화면 |

## Overview

시연 배치를 적재하면 수율을 판정해, 일탈이면 사건과 발생보고서 초안을 만들고 담당자에게 알립니다. 이후 단계는 사람이 승인할 때마다 다음 Agent가 자동으로 시작합니다.

```mermaid
flowchart LR
  D[수율 일탈 감지] --> I[발생보고서 초안]
  I --> A1{공정 엔지니어 승인}
  A1 --> R[RCA Agent]
  R --> A2{RCA 작성 완료 · QA 승인}
  A2 --> C[CAPA Agent: CA·PA 초안]
  C --> A3{QA 승인: 조치 시작}
  A3 --> X[조치 수행 기록]
  X --> E[유효성 평가 초안]
  E --> A4{QA 승인: 유효성 평가 · CAPA 보고서}
  A4 --> Z[완료보고서]
  Z --> A5{QA 승인: 종결}
```

| 용어 | 뜻 |
|---|---|
| 사건 (incident) | 배치 하나의 수율 일탈. 보고서 5종이 사건 하나에 묶입니다 |
| 발생보고서 | 일탈 사실과 범위를 적는 첫 보고서 |
| RCA | 근본원인 분석. 6M 가설을 세우고 가설마다 5 Why로 원인을 좇습니다 |
| CA·PA | 시정조치(원인 제거)·예방조치(다른 대상에 미리 적용) |
| 유효성 평가 | 조치 후 배치의 수율로 조치가 효과 있었는지 판정 |
| 공정 엔지니어 (`pro`) · 품질 담당자 (`qa`) | 시연 계정. 발생보고서와 RCA 작성은 공정 엔지니어, 나머지 승인은 품질 담당자가 합니다 |

## Features

- 수율 일탈 알림: 감지 결과를 받으면 배치 담당자에게 알림을 저장하고 SSE로 보냅니다. 같은 배치·공정·유형은 다시 만들지 않습니다.
- RCA Agent: 자료 수집, 6M 가설, 가설별 5 Why, 수율과의 통계 관계(Spearman·Mann-Whitney, Holm 보정), 원인 묶기, 우선순위의 6단계로 분석합니다. 진행 상황은 SSE로 볼 수 있습니다.
- 근거 검증: 5 Why와 CA·PA의 근거는 이번 실행에서 성공한 도구 호출만 인정합니다. 확인된 근거가 없으면 `추정`으로, 입력에 없는 수치는 "Agent 제안 수치"로 표시합니다.
- CAPA Agent: 채택 원인(R1, R2 …)마다 CA·PA 초안과 유효성 평가 계획을 씁니다. 근거는 사내 SOP를 먼저, KGMP를 보강용으로 검색합니다.
- 유효성 평가: 조치가 모두 수행되면 조치 후 배치로 초안을 씁니다. 판정(유효·미흡·판단 보류)은 규칙으로 정하고 LLM은 설명만 씁니다.
- 물어보기 (Chat): 배치 값 조회, 배치 비교, 통계, KGMP·SOP 질문, 과거 사건의 원인과 조치를 한 대화에서 묻습니다. 답은 SSE로 나옵니다.
- 보고서 권한: 저장과 승인은 그 사건의 담당 공정 엔지니어와 품질 담당자만 할 수 있습니다.
- 수율 대시보드: 운영 중인 캠페인의 배치별 수율, 배치 카드(공정별 상태, 같은 주성분 로트 평균과의 비교)를 돌려줍니다.

## 처음 쓰는 순서

1. [실행](#실행) 0~4번으로 DB, 서버, 시연 데이터를 준비합니다.
2. [시연 스크립트](#스크립트로-전체-흐름-확인)로 일탈부터 종결까지 한 번에 돌려 환경이 맞는지 확인합니다.
3. [스크립트 결과](#스크립트-결과-읽기)에서 검사 결과와 산출물을 봅니다.
4. [Swagger 진행](#swagger에서-직접-진행)에서 같은 흐름을 Swagger로 한 단계씩 해 봅니다.
5. 화면을 만든다면 [API](#api) 목록을 보고 [docs/API.md](docs/API.md)에서 자세한 동작을 확인합니다.

## Tech Stack

| 구분 | 사용 기술 |
|---|---|
| API | FastAPI, Uvicorn, Pydantic |
| Agent | LangGraph, LangChain OpenAI (모델은 `DEFAULT_MODEL`로 지정) |
| DB | PostgreSQL 18, SQLAlchemy (async), psycopg |
| 대화 메모리 | LangGraph checkpointer (`memory` 또는 `postgres`) |
| Vector DB | Qdrant (별칭 `capa_kgmp`·`capa_sop`·`capa_reason`) |
| Embedding | `intfloat/multilingual-e5-small`, ONNX Runtime (CPU) |
| 통계 | SciPy, scikit-learn, SHAP |
| 인증 | 세션 쿠키, Argon2id 비밀번호 해시 |
| 추적 (선택) | LangSmith |
| 배포 | Docker, Kubernetes(EKS), RDS |
| 환경 관리 | uv, Python 3.12 |

## Architecture

```mermaid
flowchart TD
  FE[FE / Swagger] --> API[api: 라우터·인증·SSE]
  API --> SV[services: 업무 규칙·상태 전이]
  SV --> RP[repositories: DB 쿼리]
  RP --> PG[(PostgreSQL)]
  SV --> AG[agents: RCA · CAPA · Chat]
  AG --> TL[tools: 배치 조회·통계·과거 사례·문서 검색]
  TL --> QD[(Qdrant)]
  AG --> LLM[OpenAI]
  AG --> CK[(checkpointer)]
```

요청은 `api` → `services` → `repositories` 순서로만 내려갑니다. Agent는 `services`가 시작하고, RCA·CAPA는 백그라운드로 돌면서 진행 상태를 DB에 남깁니다.

| Agent | 흐름 |
|---|---|
| RCA | `gather → hypothesize → five_why(가설마다) → relate → consolidate → prioritize → draft` |
| CAPA | 원인 × 조치 유형마다 `write(초안) → write(평가 계획) → 조치 대기 → write(유효성 평가)`. 각 `write`는 검색·작성·검증을 최대 3번 반복합니다 |
| Chat | `understand → resolve → agent ⇄ tools → respond → finalize → compact` |

그래프와 검증 규칙은 [AGENTS.md](AGENTS.md#agents--langgraph)에 자세히 있습니다.

## 업무 단계와 권한

사건의 진행 상태는 하나(`incident_report.status`)로 관리합니다. 저장과 승인은 역할만 맞아서는 안 되고, **그 배치의 담당자**여야 합니다.

| 할 일 | 누가 | 할 수 있는 상태 | 다음 상태 | 이어서 자동으로 |
|---|---|---|---|---|
| 발생보고서 승인 | 공정 엔지니어 | `발생보고서 작성 중`·`발생보고서 확인 중` | `RCA 진행 중` | RCA Agent 시작. 끝나면 `RCA 보고서 작성 중` |
| RCA 보고서 작성 완료 | 공정 엔지니어 | `RCA 보고서 작성 중` | `RCA 보고서 검토 중` | |
| RCA 보고서 승인 | 품질 담당자 | `RCA 보고서 검토 중` | `CAPA 보고서 작성 중` | CAPA Agent가 CA·PA 초안 작성 |
| CAPA 분석 승인 | 품질 담당자 | `CAPA 보고서 작성 중` | `CAPA 진행 중` | 조치가 모두 수행되면 유효성 평가 초안 작성 |
| 유효성 평가 승인 | 품질 담당자 | `CAPA 진행 중` | `완료보고서 작성 중` | 완료보고서 초안 생성 |
| CAPA 보고서 승인 | 품질 담당자 | `완료보고서 작성 중` | 그대로 | |
| 완료보고서 승인 | 품질 담당자 | `완료보고서 작성 중` | `완료` | 종결. 이후 모든 보고서는 읽기 전용 |

- 완료보고서는 CAPA 보고서를 먼저 승인해야 승인할 수 있습니다.
- 필수 칸이 비어 있으면 승인할 수 없습니다 (422, 빈 칸은 `missing_fields`).
- RCA가 실패하면 상태는 `RCA 진행 중`에 머뭅니다. 발생보고서 승인을 다시 호출하면 RCA만 다시 시작합니다.

## API

모든 경로 앞에 `/api/v1`이 붙습니다 (`/health` 제외). `{id}`는 사건의 `incident_id`입니다. 응답 예시와 자세한 동작은 [docs/API.md](docs/API.md), 요청·응답 형식은 Swagger에 있습니다.

| 영역 | Method | Path | 하는 일 |
|---|---|---|---|
| 상태 | GET | `/health` | 서버·DB 상태 |
| 인증 | POST | `/auth/login` · `/auth/logout` | 로그인(세션 쿠키 8시간)·로그아웃 |
| | GET | `/auth/status` · `/users/me` | 로그인 여부·내 정보 |
| 대시보드 | GET | `/campaigns/active` | 운영 중인 캠페인과 배치별 수율 |
| | GET | `/campaigns/history` | 과거 이력 (3개월·6개월·1년·전체·날짜 범위) |
| | GET | `/batches/{batch_no}/card` | 배치 카드 |
| 사건 | GET | `/incidents` · `/incidents/summary` | 내 사건 목록·처리 대기 카드 |
| | GET | `/incidents/events` | 목록 변경 알림 (SSE) |
| | GET | `/incidents/{id}/lifecycle` | 단계별 진행 상태 |
| | GET·PATCH | `/incidents/{id}/report` | 발생보고서 조회·저장 |
| | POST | `/incidents/{id}/approve` | 발생보고서 승인 → RCA 시작 |
| RCA | POST·GET | `/rca/{id}` | 분석 시작·결과 |
| | GET | `/rca/{id}/events` | 진행 상황 (SSE) |
| | GET | `/rca/{id}/evidence` | 6M 범주별 근거 자료 |
| | GET·PATCH | `/rca/{id}/report` | RCA 보고서 조회·저장 |
| | POST | `/rca/{id}/report/submit` · `/rca/{id}/report/approve` | 작성 완료·승인 |
| CAPA | GET·PATCH | `/capa/{id}` | CAPA 보고서 조회·저장 |
| | POST | `/capa/{id}` | CAPA Agent 다시 시작 |
| | POST | `/capa/{id}/approve` · `/capa/{id}/report/approve` | CAPA 분석 승인·CAPA 보고서 승인 |
| | GET | `/capa/{id}/actions` · `/capa/{id}/actions/{action_id}` | 조치 이행 기록 |
| | GET·PATCH | `/capa/{id}/effectiveness` | 유효성 평가 조회·저장 |
| | POST | `/capa/{id}/effectiveness/approve` | 유효성 평가 승인 |
| 완료보고서 | GET·PATCH | `/completion/{id}` | 조회·저장 |
| | POST | `/completion/{id}/approve` | 승인 → 사건 종결 |
| 알림 | GET | `/notifications` · `/notifications/unread-count` | 목록·안 읽은 수 |
| | GET | `/notifications/events` | 새 알림 (SSE) |
| | POST | `/notifications/{notification_id}/read` | 읽음 처리 |
| | POST | `/notifications/yield-events` | 수율 감지 결과 받기 |
| 물어보기 | POST·GET | `/chat/threads` · `/chat/threads/{thread_id}` | 대화 만들기·다시 열기 |
| | POST | `/chat/threads/{thread_id}/messages` | 질문 → 답 (SSE) |
| 시연 (local·dev) | POST·DELETE | `/demo/batches/{batch_no}` | 시연 배치 적재·삭제 |
| | POST | `/demo/capa/{id}/actions` | 조치 수행 |
| 예시 | GET·POST | `/products…` · `/agents…` | 샘플 제품 조회·범용 Agent 실행 |

오류 본문의 `detail`은 항상 한국어 문장이라 화면에 그대로 보여 줄 수 있습니다.

| 코드 | 뜻 |
|---|---|
| 401 | 로그인 필요 |
| 403 | 역할이 다르거나 그 배치의 담당자가 아님 |
| 404 | 없는 사건·보고서·대화 |
| 409 | 지금 상태에서 할 수 없음, 이미 승인함 (원인은 `code`) |
| 422 | 입력 오류(`errors`) 또는 필수 칸 누락(`missing_fields`) |
| 503 | DB나 문서 검색에 연결할 수 없음 |

## Directory Structure

```
app/
├── main.py              # 앱 생성, 라우터 등록, lifespan (DB·Qdrant·임베딩 준비)
├── core/                # 설정, 예외, LLM·임베딩, 통계(stats/), 로깅
├── api/                 # 라우터, 의존성, 오류 매핑, SSE 형식
│   ├── health.py        # GET /health
│   └── v1/
│       ├── auth.py      # 로그인·로그아웃·내 정보
│       ├── incidents.py # 사건 목록·발생보고서
│       ├── rca.py       # RCA 실행·진행·보고서
│       ├── capa.py      # CAPA 보고서·조치 기록·유효성 평가
│       ├── capa_agent.py   # CAPA Agent 다시 시작
│       ├── completion.py   # 완료보고서·종결
│       ├── notifications.py
│       ├── chat.py      # 물어보기
│       ├── campaigns.py # 대시보드 그래프
│       ├── batches.py   # 대시보드 배치 카드
│       ├── demo.py      # 시연 배치 적재·조치 수행 (local·dev)
│       ├── agents.py
│       └── products.py
├── services/            # 업무 로직
├── agents/              # rca/, capa/, chat/, tools/, 대화 메모리
├── repositories/        # DB·Qdrant 쿼리
├── models/              # ORM 모델 48개 (data/schema.sql을 따름)
├── schemas/             # 요청/응답 DTO
└── db/                  # DB 엔진·세션, Qdrant 클라이언트
data/
├── schema.sql           # PostgreSQL DDL 정본
├── dump.sql             # 시연 데이터
└── csv/                 # 시연 배치 원본
docs/API.md              # API별 동작
scripts/demo_scenario.py # 시연 순서 자동 실행
k8s/                     # 배포 매니페스트
tests/                   # 단위·Agent·통계·벡터 검색·DB 통합 테스트, load/ (k6 부하 테스트)
compose.yaml             # 로컬 postgres:18, seed
Dockerfile
openapi.json
AGENTS.md                # 코드 규칙, Agent 그래프, 상태 전이
```

## 실행

### 0. 준비

명령은 모두 저장소 루트에서 실행합니다.

| 도구 | 용도 |
|---|---|
| [uv](https://docs.astral.sh/uv/) | 의존성 관리. Python 3.12는 `.python-version`을 보고 uv가 설치합니다 |
| Docker | 로컬 PostgreSQL 18, 시연 데이터 적재, DB 통합 테스트 |

```bash
uv sync
cp .env.example .env
```

### 1. 환경변수

`.env`에서 아래 값을 채웁니다. 나머지 키는 `.env.example`의 기본값을 그대로 써도 됩니다.

| 키 | 없으면 | 용도 |
|---|---|---|
| `POSTGRES_USER`·`POSTGRES_PASSWORD`·`POSTGRES_DB` | `docker compose`가 실행되지 않음. 서버는 뜨지만 DB를 쓰는 API가 503, `/health`는 `database: not_configured` | DB 접속. 로컬은 아무 값이나 넣습니다 |
| `OPENAI_API_KEY` | 서버는 뜨지만 RCA·CAPA·물어보기가 실패 | LLM |
| `QDRANT_URL`·`QDRANT_API_KEY` | 서버는 뜨지만 CAPA 문서 근거와 물어보기의 KGMP·SOP 답이 비어 있음 (Agent의 문서 검색이 실패) | 값을 넣으면 서버가 이미 적재된 KGMP·SOP·논문을 읽어 와 CAPA 보고서의 문서 근거와 물어보기 답에 보여 줍니다. 읽기만 하므로 Qdrant를 따로 띄우거나 문서를 적재할 필요는 없습니다 |
| `SEED_ENGINEER_PWD_HASH`·`SEED_QA_PWD_HASH` | 시연 데이터 적재가 오류로 중단됨 | 값을 넣으면 그 해시의 비밀번호로 `pro`·`qa`에 로그인됩니다. 해시는 [실행 4](#4-시연-데이터-적재)의 명령으로 만들고 작은따옴표로 감싸 넣습니다 |
| `SESSION_SECRET` | 로컬은 재시작할 때마다 다시 로그인. dev·prod는 필수 | 세션 서명 키 (무작위 32자 이상, 모든 워커에 같은 값) |

<details>
<summary>그 밖의 설정</summary>

| 키 | 기본값 | 용도 |
|---|---|---|
| `APP_ENV` | `local` | `local`·`dev`·`prod`. 시연 API와 LangSmith 내용 숨김에 영향 |
| `CORS_ORIGINS` | `["http://localhost:3000"]` | API를 부를 프런트엔드 주소 (JSON 배열) |
| `DEFAULT_MODEL` | `.env.example` 참고 | Agent가 쓰는 LLM. 바꾸면 서버 재시작 |
| `AGENT_MEMORY_BACKEND` | `memory` | `postgres`로 두면 재시작 뒤에도 대화가 이어집니다 |
| `LOG_LEVEL`·`LOG_FORMAT` | `INFO`·`text` | 배포는 `json` |
| `RCA_*`·`CAPA_*`·`CHAT_*` | | 도구 호출 한도, 동시 실행 수, 실행 시간 제한, 대화 요약 기준 |
| `NOTIFICATION_POLL_SECONDS`·`INCIDENT_POLL_SECONDS` | | SSE 갱신 주기 |
| `QDRANT_COLLECTION_*`·`*_SEARCH_MIN_SCORE` | `capa_kgmp`·`capa_sop`·`capa_reason` | 검색할 별칭과 최소 유사도 |
| `EMBEDDING_*` | | 임베딩 모델 위치와 스레드 수. 첫 기동 때 모델(약 470MB)을 내려받습니다 |
| `LANGSMITH_*` | | [LangSmith 추적](#5-langsmith-추적-선택) |
| `POSTGRES_HOST`·`POSTGRES_PORT`·`POSTGRES_SSLMODE` | `localhost`·`5432` | 배포 환경은 RDS 엔드포인트와 `require` |

</details>

### 2. DB 띄우기

```bash
docker compose up -d     # 빈 볼륨으로 처음 뜰 때 data/schema.sql로 테이블 48개 생성
```

### 3. 서버 실행

```bash
uv run uvicorn app.main:app --reload
```

처음 실행하면 임베딩 모델(약 470MB)을 내려받느라 `Application startup complete`가 나오기까지 몇 분 걸릴 수 있습니다.

- 상태 확인: <http://localhost:8000/health>. `"status": "ok"`와 `"database": "ok"`가 보이면 DB까지 연결된 것입니다
- API 문서 (Swagger): <http://localhost:8000/docs>

### 4. 시연 데이터 적재

먼저 `pro`·`qa` 비밀번호의 해시를 만듭니다. 아래 명령에 비밀번호를 입력하면 해시가 나옵니다. 계정마다 한 번씩 실행합니다.

```bash
uv run python -c "from argon2 import PasswordHasher; from getpass import getpass; print(PasswordHasher().hash(getpass()))"
```

해시를 작은따옴표로 감싸 `.env`의 `SEED_ENGINEER_PWD_HASH`(`pro`)와 `SEED_QA_PWD_HASH`(`qa`)에 넣고 적재합니다. 이후 입력했던 비밀번호로 로그인합니다.

```bash
docker compose run --rm seed     # data/dump.sql
```

seed는 다시 실행해도 데이터가 늘지 않습니다. DB를 다시 만들라는 안내가 나오면 `docker compose down -v`(**데이터 삭제**) 후 2번부터 합니다.

| 들어가는 배치 | 캠페인 | 내용 |
|---|---|---|
| 716·717·718 (제품 17) | 144 (종료) | 717은 발생부터 종결까지 끝난 일탈 사건 |
| 850 (제품 13) | 920013 (운영 중) | 시연 배치 851·852의 비교 기준. 851·852도 이 캠페인에 들어간다 |
| 704~715 (제품 17), 838~849 (제품 13) | 143, 920012 (종료) | RCA 통계 비교용 과거 배치 24개 (합성) |

다른 사람에게 로그인을 허용할 때도 같은 명령으로 만든 해시를 `people.pwd_hash`에, 고유 ID를 `people.login_id`에 저장합니다.

### 5. LangSmith 추적 (선택)

`.env`에 아래 두 값을 넣으면 Agent 실행이 LangSmith 프로젝트 `creatorcrew-be-{APP_ENV}`로 추적됩니다.

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_...
```

- 서비스 전체가 키 1개를 씁니다. 사용자는 트레이스의 `metadata.user_id`로 구분합니다 (LangSmith 필터 `metadata_key = user_id`). 로그인 상태에서는 세션의 `person_id`를 씁니다.
- 로그의 `run_id`로 LangSmith 트레이스를 바로 찾을 수 있습니다.
- `APP_ENV=prod`에서는 입력·출력 내용을 보내지 않습니다 (`LANGSMITH_HIDE_CONTENT`로 변경). 배포 환경의 API 키는 K8s Secret으로 넣습니다.

### 로그

- 모든 응답에 `X-Request-ID` 헤더가 붙습니다. 요청에 이 헤더를 넣으면 그 값을 그대로 씁니다. 같은 요청의 모든 로그에 `request_id`가 찍히므로 문의할 때 이 값으로 검색합니다.
- 요청마다 access 로그 1줄(method, path, status, duration_ms), Agent 실행마다 `agent run finished` 1줄(토큰·도구 호출 수 등)이 남습니다. `/health` 성공 응답은 기록하지 않습니다.
- 요청 body와 Agent 메시지 내용은 기록하지 않습니다.

## 시연: 배치 851 일탈부터 종결까지

시연 데이터의 배치 851은 타정 수율이 하한 95%보다 낮은 94.002%입니다. 이 배치 하나로 일탈 감지부터 종결까지 처리합니다. [실행](#실행) 0~4번을 마치고 서버를 띄운 상태에서 시작합니다.

### 스크립트로 전체 흐름 확인

[`scripts/demo_scenario.py`](scripts/demo_scenario.py)가 아래 [Swagger 진행](#swagger에서-직접-진행)의 승인·저장 과정을 API로 대신 실행합니다. 서버를 띄운 터미널과 다른 터미널에서 실행합니다. Agent가 실제 LLM으로 돌아 끝까지 몇 분 걸립니다.

```bash
DEMO_PRO_PASSWORD=<pro 비밀번호> DEMO_QA_PASSWORD=<qa 비밀번호> uv run python scripts/demo_scenario.py
```

스크립트는 `pro`와 `qa`로 따로 로그인한 세션 두 개로 아래 순서대로 API를 부르고, 단계마다 경과 시간과 단계 이름을 한 줄씩 출력합니다. Agent가 일하는 3·6·9단계에서는 5초마다 상태를 조회합니다. 응답 코드가 예상과 다르거나 대기 시간을 넘기면 그 자리에서 멈추고 `중단` 줄을 출력합니다.

| 단계 | 세션 | 호출 | 다음으로 넘어가는 조건 | 남기는 파일 | Swagger 표 번호 |
|---|---|---|---|---|---|
| 0 | `pro`·`qa` | `POST /auth/login` | 둘 다 204 | | 1·9 |
| 1 | `pro` | `DELETE /demo/batches/851` → `POST /demo/batches/851` | 적재 201, 응답의 `incident_id`를 이후 `{id}`로 사용 | `load.json` | 2 |
| 2 | `pro` | `POST /incidents/{id}/approve` | 202, `rca_error` 없음 (RCA 시작) | | 4 |
| 3 | `pro` | `GET /rca/{id}`를 5초마다. 결과가 없으면 `GET /incidents/{id}/report`로 실패 확인 | `run.status`가 `done`. RCA가 실패·취소됐거나 `--rca-timeout`을 넘으면 중단 | `rca.json` | 5·6 |
| 4 | `pro` | `POST /rca/{id}/report/submit` | 200 | `rca_report.json` | 8 |
| 5 | `qa` | `POST /rca/{id}/report/approve` | 200 (CAPA Agent 시작) | | 9 |
| 6 | `qa` | `GET /capa/{id}`를 5초마다 | 보고서의 조치 계획이 채워짐 (그 전에는 404). `--capa-timeout` 넘으면 중단 | `capa.json` | 10 |
| 7 | `qa` | `POST /capa/{id}/approve` | 200 (조치 수행 대기) | | 11 |
| 8 | `pro` | `POST /demo/capa/{id}/actions` | 200. CA·PA 완료, 852 적재, 유효성 평가 시작 | `actions_performed.json` | 12 |
| 9 | `qa` | `GET /capa/{id}/effectiveness`를 5초마다 | Agent가 끝나고 빈 칸이 평가 의견 하나만 남음. `--eval-timeout` 넘으면 중단 | `effectiveness_draft.json` | 13 |
| 10 | `qa` | `PATCH /capa/{id}/effectiveness` → `POST …/effectiveness/approve` | 200 | `effectiveness.json` | 14 |
| 11 | `qa` | `POST /capa/{id}/report/approve` | 200 | `capa_final.json` | 15 |
| 12 | `qa` | `PATCH /completion/{id}` → `POST /completion/{id}/approve` | 200, 사건 `완료` | `completion.json` | 17·18 |
| 13 | `pro`·`qa` | `GET /notifications?limit=100` | 851 사건 알림만 모음 | `notifications_pro.json`·`notifications_qa.json` | |
| 14 | | 검사 | 저장된 JSON으로 판정, 결과 출력 | `checks.json`·`timeline.json` | |

- 1단계에서 851(과 852)을 지우므로, Swagger로 진행하던 시연 데이터는 사라집니다. `dump.sql`로 넣은 데이터는 남습니다.
- 852는 따로 적재하지 않습니다. 8단계의 조치 수행 호출이 852를 적재하는지 확인하기 위해서입니다.
- 10·12단계에서 넣는 평가 의견과 완료보고서 값은 스크립트에 고정되어 있어 Swagger 표의 예시 문구와 다릅니다.

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--base-url` | `http://localhost:8000` | 서버 주소. localhost가 아니면 실행하지 않습니다 (시연 API가 데이터를 지웁니다) |
| `--out` | `scripts/out/<날짜-시각>/` | 결과 JSON을 남길 폴더 (git에 올라가지 않음) |
| `--pro-id`·`--qa-id` | `pro`·`qa` | 로그인 ID. 비밀번호는 환경변수 `DEMO_PRO_PASSWORD`·`DEMO_QA_PASSWORD`로만 받습니다 |
| `--rca-timeout`·`--capa-timeout`·`--eval-timeout` | 600·600·300초 | 각 Agent를 기다리는 최대 시간. 서버의 RCA 제한(`RCA_RUN_TIMEOUT_SECONDS`)은 900초라, RCA가 느리면 900으로 늘립니다 |

```bash
uv run python scripts/demo_scenario.py --out /tmp/run1 --rca-timeout 900
```

### 스크립트 결과 읽기

마지막에 검사 결과와 산출물 폴더가 나옵니다. 종료 코드로 전체 결과를 먼저 봅니다. 중간에 멈춰도 그때까지 저장된 파일로 검사를 합니다.

| 종료 코드 | 뜻 | 다음 할 일 |
|---|---|---|
| 0 | 종결까지 실행, 검사 모두 통과 | [Swagger 진행](#swagger에서-직접-진행)으로 넘어갑니다 |
| 1 | 중간에 멈춤 (API 오류·대기 시간 초과) | 마지막 `중단` 줄의 메시지를 보고 [문제 해결](#문제-해결) |
| 2 | 설정 오류 (비밀번호 환경변수 없음, localhost 아님) | 명령을 고쳐 다시 실행 |
| 3 | 종결까지 실행, 검사 일부 실패 | `FAIL` 줄과 해당 JSON 확인 |

검사는 응답 JSON만 보고 Agent의 결과가 시연 목표에 맞는지 판정합니다.

| 검사 | 통과 조건 | FAIL이면 볼 파일 |
|---|---|---|
| RCA R1이 자재·방법(흡습) 원인 | R1로 묶인 가설에 6M `자재` 또는 `방법`이 있음 | `rca.json` |
| RCA R1 서술·채택 이유에 유보 문구 없음 | R1이 있고, 확인된 원인에 "확정할 수", "확인되지 않았" 같은 문구가 없음 | `rca.json` |
| RCA 5 Why가 비교시험 값 조회 | 어느 Why의 근거에 개방·밀폐 대기 비교시험 변수가 있음 | `rca.json` |
| CAPA 조치별(`CA-R1-01` 등) 유보 문구 없음 | 조치마다 설명에 유보 문구가 없음 | `capa.json` |
| CAPA R1 시정조치·예방조치 비교시험 값 인용 | 수분 3.6·3.1%, 배출력 228·153N 중 2개 이상 인용 | `capa.json` |
| CAPA 조치별 제안 수치·치핑 없음 | 조치마다 "Agent 제안 수치"나 "치핑"이 없음 | `capa.json` |
| CA ①②③ 현장 단계 | R1 시정조치가 ③까지 단계로 쓰임 | `capa.json` |
| PA 개방 3분 이내 | R1 예방조치에 SOP의 "3분"이 들어감 | `capa.json` |
| 조치 수행 한 번에 CA·PA 완료 + 평가 시작 | 한 번 호출로 계획한 CA·PA가 모두 끝나고 유효성 평가가 시작됨 | `actions_performed.json` |
| 조치 수행이 조치 후 배치 852 적재 | 852가 적재되고 수율이 하한 이상 | `actions_performed.json` |
| 유효성 종합 판정 '효과적', 조치 후 852 | 종합 판정 `효과적`, 조치 후 배치가 852 하나 | `effectiveness_draft.json` |
| 사건 종결 | 사건 상태 `완료` | `completion.json` |
| `pro`·`qa` '조치 수행·유효성 평가 완료' 알림 1건 | 각자 1건 | `notifications_pro.json`·`notifications_qa.json` |
| `pro` 알림 8건, `qa` 알림 4건 | 851 사건 알림 수 | `notifications_*.json` |

산출물 폴더에는 위 흐름 표의 파일과 아래 두 파일이 남습니다. 프롬프트를 바꾸기 전과 후에 한 번씩 실행해 같은 이름의 파일을 비교하면 달라진 점을 볼 수 있습니다.

| 파일 | 내용 |
|---|---|
| `timeline.json` | 화면에 나온 단계별 경과 시간 |
| `checks.json` | 검사 결과 |

### Swagger에서 직접 진행

스크립트가 통과했다면 Swagger(<http://localhost:8000/docs>)에서 같은 흐름을 한 단계씩 해 봅니다. 화면을 만들거나 시연을 리허설할 때 이 순서를 따릅니다. 3·7·16번(보고서 확인, 과거 사례 질문)은 스크립트가 하지 않으므로 여기서만 볼 수 있습니다.

먼저 [다시 시작하기](#다시-시작하기)대로 851을 지웁니다.

- `{id}`는 851 사건의 `incident_id`입니다. 851을 적재할 때마다 바뀌므로 2번 응답이나 알림의 `target.incident_id`에서 확인합니다.
- Swagger에서는 로그인 쿠키가 하나뿐이라, `pro`와 `qa` 차례가 바뀔 때 1번·9번처럼 다시 로그인합니다.
- 승인·발송 `POST`는 body가 없습니다. 저장 `PATCH`는 바꿀 칸만 보냅니다.
- 알림의 `target.report`(`incident`·`rca`·`capa`·`effectiveness`·`completion`)로 열 보고서 화면을 정합니다.

| 순서 | 누가 | 할 일 | 요청 | 넣을 값 | 결과 |
|---|---|---|---|---|---|
| 1 | `pro` | 로그인 | `POST /api/v1/auth/login` | `{"login_id": "pro", "password": "<pro 비밀번호>"}` | 204 |
| 2 | `pro` | 배치 적재·일탈 감지·발생보고서 | `POST /api/v1/demo/batches/851` | 없음 | 851 타정 수율 94.002% (하한 95%, 1.0%p 미달), 발생보고서 초안, `pro`·`qa`에게 `수율 일탈` 알림. 응답의 `incident_id`가 `{id}` |
| 3 | `pro` | 알림 → 발생보고서 확인 | `GET /api/v1/notifications` → `GET /api/v1/incidents/{id}/report` | 없음 | `target.incident_id` = `{id}`. 필수 칸은 초안이 채워 `missing_fields` = `[]` |
| 4 | `pro` | 발생보고서 승인 | `POST /api/v1/incidents/{id}/approve` | 없음 | 202, `RCA 진행 중`, RCA 자동 시작 |
| 5 | `pro` | RCA 진행 보기 (최대 15분) | `GET /api/v1/rca/{id}/events` (SSE) | 없음 | 6단계 진행 → `RCA 보고서 작성 중`, `pro`·`qa`에게 `RCA 보고서 작성 완료` 알림 |
| 6 | `pro` | RCA 결과·보고서 확인 (고칠 칸만 PATCH) | `GET /api/v1/rca/{id}`, `GET /api/v1/rca/{id}/report` | 예: `PATCH /api/v1/rca/{id}/report` `{"limitations": "외기 온도 기록 없음"}` | 필수 칸(`department`·`investigation_scope`·`observed_problem`)은 Agent가 채움 |
| 7 | `pro` | 과거 사례 묻기 | `POST /api/v1/chat/threads` `{}` → `POST /api/v1/chat/threads/{thread_id}/messages` | `{"message": "717 사건의 근본원인과 실제로 수행한 CAPA는?"}` | 717의 R1(용기 개방 대기 흡습)·조치·수행일·유효성 판정 |
| 8 | `pro` | RCA 보고서 작성 완료 | `POST /api/v1/rca/{id}/report/submit` | 없음 | `RCA 보고서 검토 중` |
| 9 | `qa` | 로그인 → RCA 승인 | `POST /api/v1/auth/login` → `POST /api/v1/rca/{id}/report/approve` | `{"login_id": "qa", "password": "<qa 비밀번호>"}` | `CAPA 보고서 작성 중`, `pro`에게 `RCA 보고서 승인 완료` 알림, CAPA Agent 자동 시작 |
| 10 | `qa` | CAPA 알림 → 보고서 확인 | `GET /api/v1/capa/{id}` | 고칠 때만 `PATCH /api/v1/capa/{id}` | CAPA Agent가 끝나면 `pro`·`qa`에게 `CAPA 분석 완료` 알림. 원인마다 `CA-R1-01`·`PA-R1-01` …, 담당 = `pro`, 기한 = 오늘 + 30일 |
| 11 | `qa` | CAPA 분석 승인 (조치 시작) | `POST /api/v1/capa/{id}/approve` | 없음 | `CAPA 진행 중` (조치 수행 대기), `pro`에게 `CAPA 분석 승인 완료` 알림 |
| 12 | `pro` | 시정조치·예방조치 수행 → 조치 후 배치 생산 | `POST /api/v1/demo/capa/{id}/actions` | 없음 | 사건의 CA·PA 전부에 수행일·증빙·`완료`를 한 번에 기록하고, 조치 후 배치 852를 적재(`loaded_batch`, 수율 98.3%로 회복). `evaluation_started` = `true`, 852로 유효성 평가 초안 자동 시작 |
| 13 | `qa` | 유효성 평가 알림 → 초안 확인 | `GET /api/v1/capa/{id}/effectiveness` | 없음 | `pro`·`qa`에게 `조치 수행·유효성 평가 완료` 알림. 852가 하한 95% 이상이고 평균이 94.002%보다 높아 종합 판정 초안 `효과적`. 사건은 `CAPA 진행 중` |
| 14 | `qa` | 유효성 평가 저장·승인 | `PATCH /api/v1/capa/{id}/effectiveness` → `POST …/effectiveness/approve` | `{"review_opinion": "조치 후 852 수율 98.3% 회복, 재발 없음"}` | 사건 `완료보고서 작성 중`. 평가 의견·종합 판정이 비면 422 `missing_fields` |
| 15 | `qa` | CAPA 보고서 승인 | `POST /api/v1/capa/{id}/report/approve` | 없음 | `pro`에게 `CAPA 보고서 승인 완료` 알림. 사건은 `완료보고서 작성 중` 그대로, 완료보고서 `can_approve` = true |
| 16 | `qa` | 완료보고서 확인 | `GET /api/v1/completion/{id}` | 없음 | 유효성 평가 결과가 들어간 초안 (`CR-…`). 빈 필수 칸은 `missing_fields`(`final_disposition`·`qa_review_comment`) |
| 17 | `qa` | 완료보고서 저장 | `PATCH /api/v1/completion/{id}` | `{"final_disposition": "출하 승인", "qa_review_comment": "조치 후 852 수율 98.3% 회복 확인"}` | `missing_fields` = `[]`. `final_disposition`은 `출하 승인`·`폐기`·`재가공` 중 하나 |
| 18 | `qa` | 완료보고서 승인 | `POST /api/v1/completion/{id}/approve` | 없음 | `완료` (종결), `pro`에게 `완료보고서 승인 완료` 알림. 15번을 건너뛰었으면 409 `capa_report_pending`, 필수 칸이 비어 있으면 422 `missing_fields` |

끝나면 851 알림은 `pro` 8건(수율 일탈 + 진행 알림 7종), `qa` 4건(수율 일탈 + Agent 작업 완료 3종)입니다.

- 12번은 사건 담당자라면 `pro`·`qa` 누구나 부를 수 있습니다. 조치 담당은 `pro`입니다.
- 852를 먼저 `POST /api/v1/demo/batches/852`로 넣었다면 12번은 그 배치를 그대로 씁니다.

### 다시 시작하기

`DELETE /api/v1/demo/batches/851`을 부른 뒤 Swagger 표의 2번부터 합니다. 851·852와 그 배치에서 생긴 알림·보고서를 모두 지우고, 실행 중인 RCA·CAPA도 멈춥니다. `dump.sql`로 넣은 데이터는 남습니다.

### 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `pro 로그인 실패 (401)` | 비밀번호가 seed할 때 넣은 해시와 맞지 않습니다. seed는 다시 실행해도 기존 데이터를 바꾸지 않으므로, 해시를 바꿨다면 `docker compose down -v` 후 DB와 seed를 다시 만듭니다 |
| `/demo/... → 404` | `APP_ENV`가 `prod`면 시연 API가 없습니다. `local`·`dev`로 서버를 다시 띄웁니다 |
| `rca 600초 안에 끝나지 않음` | LLM 응답이 느립니다. `--rca-timeout`을 늘리거나 서버 로그에서 RCA 진행을 확인합니다 |
| `rca 실패: …`·`rca 시작 실패: …` | 서버 로그에서 `agent run finished`와 오류를 찾습니다. `OPENAI_API_KEY`·`DEFAULT_MODEL`을 확인합니다 |
| CAPA 단계에서 대기 시간 초과 | `.env`에 `QDRANT_URL`·`QDRANT_API_KEY` 값이 들어 있는지, 서버 로그에 문서 검색 오류가 있는지 확인합니다 |

실패한 요청의 서버 로그는 [로그](#로그)의 `X-Request-ID`로 찾습니다.

## DB 관리

스키마 정본은 [data/schema.sql](data/schema.sql)입니다 (ERDCloud [ERD261123](https://www.erdcloud.com/d/cw6cACeMK35PEp39Z) 기준). `ALTER` 스크립트는 두지 않고, 스키마가 바뀌면 DB를 다시 만듭니다.

| 환경 | 적용 방법 |
|---|---|
| 로컬 | `docker compose up -d`. 빈 볼륨으로 처음 뜰 때 자동 적용 |
| 로컬 재생성 | `docker compose down -v && docker compose up -d` (**데이터 삭제**) |
| RDS | 아래 RDS 만들기 |

스키마를 바꿀 때는 ERDCloud → `data/schema.sql` → `app/models/` 순서로 고치고 `uv run pytest tests/db`로 SQL과 ORM이 맞는지 확인합니다.

main에 병합하면 서버는 바로 배포되지만 DB 변경은 자동으로 적용되지 않습니다. 스키마가 바뀐 변경은 배포에 맞춰 RDS를 다시 만듭니다.

### 주요 테이블

전체 48개 중 업무 흐름에 쓰는 표입니다.

| 영역 | 테이블 |
|---|---|
| 배치 기록 | `manufacturing_order`(제조지시), `batch_record`, `br_step`(공정 기록), `br_ipc_result`(공정 중 검사), `br_tableting_log`(타정 기록), `campaign` |
| 사건·발생보고서 | `incident_report`, `incident_loss` |
| RCA | `rca_report`, `rca_hypothesis`(6M 가설), `rca_five_why`, `rca_root_cause`, `rca_agent_run`(실행·진행 기록) |
| CAPA·유효성 평가 | `capa_plan`, `capa_action`(CA·PA), `capa_action_revision`(검토 이력), `capa_effectiveness_review`, `capa_agent_run` |
| 완료보고서 | `completion_report` |
| 사람·알림·대화 | `people`, `notification`, `chat_thread` |

### RDS 만들기

배포 환경변수: `POSTGRES_HOST`(RDS 엔드포인트), `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_SSLMODE=require`

처음 만들 때는 2번부터 합니다. 로컬의 `data` 폴더에서 실행합니다.

```bash
export PGHOST=<endpoint> PGDATABASE=<db> PGUSER=<user> PGSSLMODE=require

# 1. 다시 만들 때만: 모든 데이터를 지운다 (되돌릴 수 없음)
psql -X -v ON_ERROR_STOP=1 -c 'DROP SCHEMA IF EXISTS agent_memory CASCADE; DROP SCHEMA public CASCADE; CREATE SCHEMA public;'
# 2. 스키마
psql -X -v ON_ERROR_STOP=1 -f schema.sql
# 3. 시연 데이터
export SEED_ENGINEER_PWD_HASH='<해시>' SEED_QA_PWD_HASH='<해시>'
psql -X -q -f dump.sql
```

`agent_memory`(Agent 대화 기록)도 같이 지워야 합니다. 남겨 두면 ID가 1부터 다시 시작해 새 사건이 예전 CAPA 기록을 이어받을 수 있습니다. 이 스키마는 서버가 시작할 때 만들므로, 다시 만든 뒤 서버를 재시작합니다.

## 배포

`main`에 push하면 GitHub Actions([deploy.yml](.github/workflows/deploy.yml))가 이미지를 만들어 ECR에 올리고 EKS에 적용합니다. `main`으로 가는 PR은 `develop`에서만 올릴 수 있고, 모든 PR은 [CI](.github/workflows/ci.yml)(ruff, 포맷, pytest)를 거칩니다.

| 항목 | 내용 |
|---|---|
| 실행 | Pod 2개, 하나씩 교체 |
| 설정 | [k8s/backend.yaml](k8s/backend.yaml)의 ConfigMap. 시연 API를 쓰려고 `APP_ENV=dev`로 둡니다 |
| 비밀값 | K8s Secret `rds-credentials`(DB 비밀번호), `app-secrets`(OpenAI·Qdrant·LangSmith·세션 키). 배포 전에 클러스터에 있어야 합니다 |
| 대화 메모리 | `postgres`. Pod 두 개가 같은 대화를 봅니다 |
| 임베딩 모델 | 이미지에 포함되어 있어 시작할 때 내려받지 않습니다 |

DB 스키마는 자동으로 바뀌지 않습니다. [DB 관리](#db-관리)를 봅니다.

## 테스트

```bash
uv run pytest            # Docker가 켜져 있으면 testcontainers로 postgres:18을 띄워 DB 통합 테스트까지 실행
uv run ruff check .
uv run ruff format .
```

### 부하 테스트 (k6)

`tests/load/tc04.js`는 동시 사용자 50명이 화면별 API를 30회씩 조회해 응답 시간 P95가 3초 이하인지 봅니다. 조회만 하고 LLM은 쓰지 않으며, 약 3분 걸립니다.

[실행 2](#2-db-띄우기)·[실행 4](#4-시연-데이터-적재)를 마치고 서버를 띄운 뒤 실행합니다. k6는 설치하지 않고 Docker로 돌립니다.

```bash
PRO_PW=<pro 비밀번호> QA_PW=<qa 비밀번호> \
  docker run --rm -i -e PRO_PW -e QA_PW grafana/k6 run - < tests/load/tc04.js
# 사용자 수·서버: -e VUS=2 -e BASE_URL=http://host.docker.internal:8010
```

종료 코드가 0이 아니면 P95가 낮아도 실패입니다. 로그인에 실패하면 바로 멈춥니다.

의존성을 추가하면 `pyproject.toml`과 `uv.lock`을 함께 커밋합니다.

```bash
uv add <package>          # 런타임
uv add --dev <package>    # 개발용
```

## 한계

- 수율 감지 API(`POST /notifications/yield-events`)는 알림만 만듭니다. 사건과 발생보고서 초안은 시연 배치 적재에서만 생깁니다.
- CA·PA 초안은 사람의 단계별 검토 없이 만들어지고, 사람은 보고서 단위로만 승인합니다. 승인 전에 CA·PA의 문서 근거와 "Agent 제안 수치"를 직접 확인해야 합니다.
- RCA 통계 비교에 쓰는 과거 배치 24개는 합성 데이터라서, 시연 결과의 통계값이 실제 공정을 대표하지 않습니다.

## 참고자료

- [AGENTS.md](AGENTS.md): 코드 규칙, Agent 그래프, 검증 규칙, 상태 전이
- [agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit): Agent API 구조를 차용
- [FastAPI](https://fastapi.tiangolo.com/) · [LangGraph](https://langchain-ai.github.io/langgraph/) · [Qdrant](https://qdrant.tech/documentation/)
