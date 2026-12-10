# CreatorCrew BE

FastAPI 기반 백엔드 서버 (Layered Architecture) + LangGraph 에이전트 서비스 골격

## Requirements

- [uv](https://docs.astral.sh/uv/) (Python 3.12는 uv가 `.python-version` 기준으로 자동 설치)
- Docker (로컬 PostgreSQL 18, DB 통합 테스트)

## Getting Started

```bash
# 1. 의존성 설치 (.venv 생성)
uv sync

# 2. 환경변수 설정 (POSTGRES_PASSWORD는 로컬용으로 아무 값이나 지정)
cp .env.example .env

# 3. 로컬 PostgreSQL 18 기동 (첫 기동 시 data/schema.sql로 테이블 46개 생성)
docker compose up -d

# 4. 개발 서버 실행
uv run uvicorn app.main:app --reload
```

- Health check: http://localhost:8000/health
- API docs (Swagger): http://localhost:8000/docs

LLM을 쓰려면 `.env`에 `OPENAI_API_KEY`를 설정합니다. 키가 없어도 서버는 기동됩니다.
`POSTGRES_*`가 비어 있어도 기동되며, 이때 `/health`는 `database: not_configured`, DB 의존 API는 503을 반환합니다.

## Logging

| 설정 | 값 |
|---|---|
| `LOG_LEVEL` | `DEBUG` / `INFO`(기본) / `WARNING` / `ERROR` |
| `LOG_FORMAT` | `text`(기본, 로컬) / `json`(배포·EKS, 한 줄 JSON) |

- 모든 응답에 `X-Request-ID` 헤더가 붙습니다. 요청에 이 헤더를 넣으면 그 값을 그대로 씁니다. 같은 요청의 모든 로그에 `request_id`가 찍히므로 문의 시 이 값으로 검색합니다.
- 요청마다 access 로그 1줄(method, path, status, duration_ms), 에이전트 실행마다 `agent run finished` 1줄(토큰·툴 호출 수 등)이 남습니다. `/health` 성공 응답은 기록하지 않습니다.
- 요청 body와 에이전트 메시지 내용은 기록하지 않습니다.

## LangSmith Tracing

`.env`에 아래 두 값을 넣으면 에이전트 실행이 LangSmith 프로젝트 `creatorcrew-be-{APP_ENV}`로 추적됩니다 (`langchain-teddynote` 불필요).

```bash
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=lsv2_...
```

- 서비스 전체가 키 1개를 씁니다. 서비스 사용자는 트레이스의 `metadata.user_id`로 구분합니다 (LangSmith 필터 `metadata_key = user_id`). 로그인 상태에서는 세션의 `person_id`를 씁니다. 일반 에이전트의 익명 호출은 기존 body의 `user_id`를 사용할 수 있습니다.
- 로그의 `run_id`로 LangSmith 트레이스를 바로 찾을 수 있습니다.
- `APP_ENV=prod`에서는 입력/출력 내용을 보내지 않습니다 (`LANGSMITH_HIDE_CONTENT`로 변경 가능). 배포 환경의 API 키는 K8s Secret으로 주입합니다.

## Database

스키마 정본은 [data/schema.sql](data/schema.sql)입니다 (ERDCloud [ERD261123](https://www.erdcloud.com/d/cw6cACeMK35PEp39Z) 기준).

| 환경 | 적용 방법 |
|---|---|
| 로컬 | `docker compose up -d` — 빈 볼륨으로 처음 뜰 때 자동 적용 |
| 로컬 재생성 | `docker compose down -v && docker compose up -d` (**데이터 삭제**) |
| RDS | 아래 [RDS 만들기](#rds-만들기) |

시연 데이터는 [data/dump.sql](data/dump.sql) 하나입니다. `schema.sql`을 적용한 DB에 한 번 실행하면 끝납니다 ([시연 환경 만들기](#시연-환경-만들기)).

배포 환경 `.env`/환경변수: `POSTGRES_HOST`(RDS 엔드포인트), `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_SSLMODE=require`

스키마 변경 절차: ERDCloud → `data/schema.sql` → `app/models/` → `uv run pytest tests/db` (SQL과 ORM 일치 검사). `ALTER` 스크립트는 두지 않고, 스키마가 바뀌면 DB를 다시 만듭니다.

main에 병합하면 서버가 바로 배포되지만 DB 변경은 자동으로 적용되지 않습니다. 스키마가 바뀐 변경은 배포에 맞춰 RDS를 다시 만듭니다.

### RDS 만들기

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

`agent_memory`(에이전트 대화 기록)도 같이 지워야 합니다. ID가 1부터 다시 시작해 새 사건이 예전 CAPA 기록을 이어받을 수 있습니다. 이 스키마는 서버가 시작할 때 만들므로, 다시 만든 뒤 서버를 재시작합니다.

### 시연 환경 만들기

Docker만 있으면 어느 컴퓨터에서나 같은 수율 일탈 시나리오를 만들 수 있습니다. 호스트에 psql은 필요 없습니다.

1. `cp .env.example .env` 후 `POSTGRES_USER`·`POSTGRES_PASSWORD`·`POSTGRES_DB`와 `SEED_ENGINEER_PWD_HASH`·`SEED_QA_PWD_HASH`를 채웁니다. 해시는 슬랙에 공유된 값을 작은따옴표로 감싸 넣습니다.
2. DB를 띄우고 시연 데이터를 적재합니다.

```bash
docker compose up -d             # data/schema.sql 자동 적용
docker compose run --rm seed     # data/dump.sql
uv run uvicorn app.main:app      # 서버 실행
```

| 들어가는 배치 | 캠페인 | 내용 |
|---|---|---|
| 716·717·718 (제품 17) | 144 (종료) | 717은 발생부터 종결까지 끝난 일탈 사건 (2026년 8~9월) |
| 850 (제품 13) | 920013 (운영 중) | 시연 배치 851·852의 비교 기준. 2026년 12월 10일 타정 (시연 전날) |
| 851~861 (제품 13) | 920013 (운영 중) | **예정 배치** — 제조지시·공정 기준만 있고 기록이 없다. 캠페인은 850~861 12배치, 지시일은 12월 10일~20일. 851·852는 시연 API가 기록을 채운다 |
| 704~715 (제품 17), 838~849 (제품 13) | 143, 920012 (종료) | RCA 통계 비교용 과거 배치 24개 (합성, 기준 배치와 같은 주성분 로트) |

주성분 로트는 `AP13-2611-001`·`AP17-2607-001`(주성분 + 제품 코드 + 입고 연월 + 일련번호), 타정 설비는 `TP-01 회전식 타정기`입니다.

3. 시연은 Swagger(<http://localhost:8000/docs>)에서 아래 순서로 진행합니다.
   알림의 `target.incident_id`·`target.report`(`incident`·`rca`·`capa`·`effectiveness`·`completion`)로 열 보고서 화면을 정합니다.

아래 `{id}`는 851 사건의 `incident_id`입니다. 851을 적재할 때마다 바뀌므로 적재 응답이나 알림의 `target.incident_id`에서 확인합니다.
승인·발송 `POST`는 body가 없습니다.

| 순서 | 누가 | 할 일 | 요청 | 넣을 값 | 결과 |
|---|---|---|---|---|---|
| 1 | `pro` | 로그인 | `POST /api/v1/auth/login` | `{"login_id": "pro", "password": "<공유된 비밀번호>"}` | 204 |
| 2 | `pro` | 배치 적재·일탈 감지·발생보고서 | `POST /api/v1/demo/batches/851` | — | 851 타정 수율 94.002% (하한 95%, 1.0%p 미달), 발생보고서 초안, `pro`·`qa`에게 `수율 일탈` 알림. 응답의 `incident_id`가 `{id}` |
| 3 | `pro` | 알림 → 발생보고서 확인 | `GET /api/v1/notifications` → `GET /api/v1/incidents/{id}/report` | — | `target.incident_id` = `{id}`. 필수 칸은 초안이 채워 `missing_fields` = `[]` |
| 4 | `pro` | 발생보고서 승인 | `POST /api/v1/incidents/{id}/approve` | — | 202, `RCA 진행 중`, RCA 자동 시작 |
| 5 | `pro` | RCA 진행 보기 (최대 15분) | `GET /api/v1/rca/{id}/events` (SSE) | — | 6단계 진행 → `RCA 보고서 작성 중`, `pro`·`qa`에게 `RCA 보고서 작성 완료` 알림 |
| 6 | `pro` | RCA 결과·보고서 확인 (고칠 칸만 PATCH) | `GET /api/v1/rca/{id}`, `GET /api/v1/rca/{id}/report` | 예: `PATCH /api/v1/rca/{id}/report` `{"limitations": "외기 온도 기록 없음"}` | 필수 칸(`department`·`investigation_scope`·`observed_problem`)은 Agent가 채움 |
| 7 | `pro` | 과거 사례 묻기 | `POST /api/v1/chat/threads` `{}` → `POST /api/v1/chat/threads/{thread_id}/messages` | `{"message": "717 사건의 근본원인과 실제로 수행한 CAPA는?"}` | 717의 R1(용기 개방 대기 흡습)·조치·수행일·유효성 판정 |
| 8 | `pro` | RCA 보고서 작성 완료 | `POST /api/v1/rca/{id}/report/submit` | — | `RCA 보고서 검토 중` |
| 9 | `qa` | 로그인 → RCA 승인 | `POST /api/v1/auth/login` → `POST /api/v1/rca/{id}/report/approve` | `{"login_id": "qa", "password": "<공유된 비밀번호>"}` | `CAPA 보고서 작성 중`, `pro`에게 `RCA 보고서 승인 완료` 알림, CAPA Agent 자동 시작 |
| 10 | `qa` | CAPA 알림 → 보고서 확인 | `GET /api/v1/capa/{id}` | 고칠 때만 `PATCH /api/v1/capa/{id}` | CAPA Agent가 끝나면 `pro`·`qa`에게 `CAPA 분석 완료` 알림. 원인마다 `CA-R1-01`·`PA-R1-01` …, 담당 = `pro`, 기한 = 오늘 + 30일 |
| 11 | `qa` | CAPA 분석 승인 (조치 시작) | `POST /api/v1/capa/{id}/approve` | — | `CAPA 진행 중` (조치 수행 대기), `pro`에게 `CAPA 분석 승인 완료` 알림 |
| 12 | `qa` | 시정조치·예방조치 수행 → 조치 후 배치 생산 | `POST /api/v1/demo/capa/{id}/actions` | — | 사건의 CA·PA 전부에 수행일·증빙·`완료`를 한 번에 기록하고, 조치 후 배치 852를 적재(`loaded_batch`, 수율 98.3%로 회복). `evaluation_started` = `true`, 852로 유효성 평가 초안 자동 시작 |
| 13 | `qa` | 유효성 평가 알림 → 초안 확인 | `GET /api/v1/capa/{id}/effectiveness` | — | `pro`·`qa`에게 `조치 수행·유효성 평가 완료` 알림 (조치 수행과 평가 완료를 함께 알림). 852가 하한 95% 이상이고 평균이 94.002%보다 높아 종합 판정 초안 `효과적`. 사건은 `CAPA 진행 중` |
| 14 | `qa` | 유효성 평가 저장·승인 | `PATCH /api/v1/capa/{id}/effectiveness` → `POST …/effectiveness/approve` | `{"review_opinion": "조치 후 852 수율 98.3% 회복, 재발 없음"}` | 사건 `완료보고서 작성 중`. 평가 의견·종합 판정이 비면 422 `missing_fields` |
| 15 | `qa` | CAPA 보고서 승인 | `POST /api/v1/capa/{id}/report/approve` | — | `pro`에게 `CAPA 보고서 승인 완료` 알림. 사건은 `완료보고서 작성 중` 그대로, 완료보고서 `can_approve` = true |
| 16 | `qa` | 완료보고서 확인 | `GET /api/v1/completion/{id}` | — | 유효성 평가 결과가 들어간 초안 (`CR-…`). 빈 필수 칸은 `missing_fields`(`final_disposition`·`qa_review_comment`) |
| 17 | `qa` | 완료보고서 저장 | `PATCH /api/v1/completion/{id}` | `{"final_disposition": "출하 승인", "qa_review_comment": "조치 후 852 수율 98.3% 회복 확인"}` | `missing_fields` = `[]`. `final_disposition`은 `출하 승인`·`폐기`·`재가공` 중 하나 |
| 18 | `qa` | 완료보고서 승인 | `POST /api/v1/completion/{id}/approve` | — | `완료` (종결), `pro`에게 `완료보고서 승인 완료` 알림. 15번을 건너뛰었으면 409 `capa_report_pending`, 필수 칸이 비어 있으면 422 `missing_fields` |

끝나면 851 알림은 `pro` 8건(수율 일탈 + 진행 알림 7종), `qa` 4건(수율 일탈 + Agent 작업 완료 3종)입니다.

**처음부터 다시 시연하기**: `DELETE /api/v1/demo/batches/851`. 851·852의 기록과 그 배치에서 생긴 알림·보고서를 모두 지우고
실행 중인 RCA·CAPA도 멈춥니다. 제조지시·공정 기준은 남아 851·852가 다시 **예정 배치**가 됩니다 — 수율 대시보드의
캠페인은 배치 수·순서가 그대로입니다. `dump.sql`로 넣은 데이터는 남습니다. 이어서 2번부터 다시 합니다.

적재(`POST /api/v1/demo/batches/{851|852}`)도 새 제조지시를 만들지 않고 예정 제조지시를 채웁니다 (`order_id`·캠페인·지시일 그대로).

적재한 배치의 일시(타정 시작·종료, 제조완료일, 관측·IPC 시각, 발생 시각 등)는 모두 **적재 시각 기준**입니다. 타정 종료가
적재한 시각이고, 시작·중간 기록은 CSV의 간격 그대로 그 앞에 찍힙니다. 같은 타정기라 852의 타정 시작이 851 타정 종료보다
이르면(851 직후 852를 적재하면) 852는 851 종료 1분 뒤에 타정을 시작한 것으로 찍힙니다.

시연 API는 `APP_ENV`가 `local`·`dev`일 때만 있고 로그인이 필요합니다.

852는 따로 적재하지 않습니다. 12번 조치 수행이 852가 없으면 적재한 뒤 유효성 평가를 시작합니다
(조치 수행 → 조치 후 배치 생산 → 유효성 평가). 852를 먼저 `POST /api/v1/demo/batches/852`로 넣었다면 그 배치를 그대로 씁니다.

`seed`를 다시 실행해도 데이터가 늘지 않습니다. DB를 다시 만들라는 안내가 나오면 `docker compose down -v`(**데이터 삭제**) 후 처음부터 실행합니다.

| 로그인 ID | 역할 | 시연에서 하는 일 |
|---|---|---|
| `pro` | 공정 엔지니어 | 851 일탈 알림 확인 → 발생보고서 승인 → RCA 확인·과거 사례 질문 → RCA 보고서 작성 완료 |
| `qa` | 품질 담당자 | RCA 승인 → CAPA 분석 승인 → 조치 수행 → 유효성 평가 저장·승인 → CAPA 보고서 승인 → 완료보고서 저장·승인 |

비밀번호를 직접 정하려면 해시를 만들어 두 키에 넣습니다.

```bash
uv run python -c "from argon2 import PasswordHasher; from getpass import getpass; print(PasswordHasher().hash(getpass()))"
```

### 시연 시나리오 스크립트 (배치 프로그램)

`scripts/demo_scenario.py`는 위 시연 순서를 사람 대신 API로 한 번에 실행하는 배치 프로그램입니다.
시연 영상 촬영 전 리허설이나 프롬프트를 바꾼 뒤 결과를 비교할 때 씁니다.
RCA·CAPA·유효성 평가는 실제 LLM으로 돌아 끝까지 수 분이 걸립니다.

실행하는 순서 (`tests/db/test_demo.py::_close_851`과 같음):

1. 851 삭제(있으면) → 851 적재 (수율 일탈, 발생보고서 초안)
2. `pro` 발생보고서 승인 → RCA 끝날 때까지 대기 → RCA 보고서 작성 완료
3. `qa` RCA 승인 → CAPA 보고서 초안 대기 → CAPA 분석 승인
4. 조치 수행 (`POST /api/v1/demo/capa/{id}/actions`) — CA·PA 완료, **조치 후 배치 852를 이 호출이 적재**
5. 852로 쓴 유효성 평가 초안 대기 → 평가 의견 저장·승인 → CAPA 보고서 승인
6. 완료보고서 저장·승인 (종결) → 두 사람의 알림 수집

준비: 위 "시연 환경 만들기"의 1·2번(DB, `seed`)을 마치고 서버를 띄워 둡니다 (`uv run uvicorn app.main:app`, `.env`에 LLM 키).

```bash
DEMO_PRO_PASSWORD=<pro 비밀번호> DEMO_QA_PASSWORD=<qa 비밀번호> uv run python scripts/demo_scenario.py

# 옵션
uv run python scripts/demo_scenario.py --base-url http://localhost:8000 --out /tmp/run1 \
  --rca-timeout 600 --capa-timeout 600 --eval-timeout 300
```

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--base-url` | `http://localhost:8000` | 서버 주소. localhost가 아니면 실행하지 않는다 (시연 API가 데이터를 지운다) |
| `--out` | `scripts/out/<시각>/` | 단계별 응답 JSON·`timeline.json`·`checks.json`을 남길 폴더 (git에 올라가지 않음) |
| `--pro-id`·`--qa-id` | `pro`·`qa` | 공정 엔지니어·품질 담당자 로그인 ID. 비밀번호는 환경변수로만 받는다 |
| `--rca-timeout`·`--capa-timeout`·`--eval-timeout` | 600·600·300초 | 단계별 최대 대기 시간 |

끝나면 검사 결과를 `PASS`/`FAIL`로 출력합니다. 조치 수행이 852를 적재했는지, 유효성 평가 조치 후 배치가 852이고 종합 판정이 `효과적`인지,
사건이 종결됐는지, 알림 수(`pro` 8건·`qa` 4건)와 RCA·CAPA 문장 규칙(유보 문구, 비교시험 값 인용)을 봅니다.
검사가 실패해도 실행은 끝까지 갑니다.

| 종료 코드 | 뜻 |
|---|---|
| 0 | 종결까지 실행, 검사 모두 통과 |
| 1 | 중간에 멈춤 (API 오류·대기 시간 초과) |
| 2 | 설정 오류 (비밀번호 환경변수 없음, localhost 아님) |
| 3 | 종결까지 실행, 검사 일부 실패 |

시작할 때 851(과 852)을 지우므로 직접 진행하던 시연 데이터는 사라집니다. `dump.sql`로 넣은 데이터는 남습니다.

## Product API (샘플 도메인)

DB 계층(repository → service → api) 패턴 예시입니다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/products?limit=20&offset=0` | 제품 목록 (`limit` 1~100) |
| GET | `/api/v1/products/{product_id}` | 제품 단건 (없으면 404) |

## Agent API

[agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit) 구조를 차용한 에이전트 실행 API입니다. 대화형으로 등록된 에이전트는 아직 없습니다 (`rca`·`capa`·`chat`은 입력 데이터가 필요해 전용 API로만 실행).

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/agents` | 등록된 에이전트 |
| POST | `/api/v1/agents/{agent_id}/invoke` | 실행 후 최종 메시지 반환 |
| POST | `/api/v1/agents/{agent_id}/stream` | SSE 스트리밍 (`data: {...}` … `data: [DONE]`) |

요청 본문: `{"message": "...", "thread_id": "...(선택)", "agent_config": {}}`
LLM 모델은 요청에서 고를 수 없고 서버 설정 `DEFAULT_MODEL`로 정합니다 (바꾸면 서버 재시작).
같은 `thread_id`로 요청하면 대화가 이어집니다. 대화 메모리는 `AGENT_MEMORY_BACKEND`로 고릅니다:
`memory`(기본, 재시작 시 사라짐) / `postgres`(`POSTGRES_*` DB의 `agent_memory` 스키마에 저장, 물어보기 세션 유지에 권장).

## 사용자 인증과 마이페이지

로그인을 허용할 사람의
`people.login_id`에 고유 ID를, `pwd_hash`에 Argon2id 해시를 저장합니다. 해시는
`uv run python -c 'from argon2 import PasswordHasher; from getpass import getpass; print(PasswordHasher().hash(getpass()))'`
로 생성할 수 있습니다. dev·prod는 모든 워커에 동일한 `SESSION_SECRET`(무작위 32자 이상)이 필요합니다.
로컬에서 키를 생략하면 앱 재시작 시 다시 로그인해야 합니다.

| 요청 | 응답 |
|---|---|
| `POST /api/v1/auth/login` · JSON `{"login_id":"…","password":"…"}` | 성공 시 204와 8시간 세션 쿠키, 자격 증명 불일치 시 401 |
| `POST /api/v1/auth/logout` | 204, 브라우저 세션 쿠키 삭제 |
| `GET /api/v1/auth/status` | 200, `{"authenticated":true}` 또는 `{"authenticated":false}` |
| `GET /api/v1/users/me` | 로그인한 사람의 `person_id`, `login_id`, `person_name`, `role`, `department`(없으면 null). 미로그인은 401 |

채팅과 개인 알림에는 로그인 쿠키가 필요합니다. 아래 curl 예시는 로그인 응답을
`-c "$COOKIE_JAR"`로 저장한 쿠키 파일을 사용합니다. 다른 origin에서 호출하는 프런트엔드는
`CORS_ORIGINS`에 등록하고 fetch에 `credentials: "include"`, EventSource에
`{withCredentials: true}`를 지정합니다. 쿠키는 SameSite=Lax이므로 프런트와 API를 같은 사이트에서
제공하고, 운영 환경에서는 HTTPS를 사용합니다. 인증 도입 전 대화는 검증된 소유자 연결이 있어야 열 수 있습니다.

## 공통 응답 형식

- **시각**은 모두 KST이고 `+09:00`이 붙습니다 (예: `2021-01-22T04:13:00+09:00`). 요청에 시간대를 빼면 KST로 봅니다.
- **오류**의 `detail`은 항상 한국어 문자열입니다. 상황에 따라 아래 칸이 더 붙습니다.

| 칸 | 언제 |
|---|---|
| `code` | 같은 상태 코드의 원인 구별. RCA 시작 409: `rca_running`(실행 중), `rca_locked`(CAPA로 잠김), `rca_invalid_status`(상태가 맞지 않음) |
| `errors` | 입력 검증 실패(422)에서 문제가 된 칸 `[{"loc": ["body", "message"], "type": "missing", "msg": "Field required"}]` |
| `missing_fields` | 승인에 필요한데 빈 보고서 칸 (422) |

이전에 UTC로 저장된 시각은 자동으로 고쳐지지 않아 9시간 이르게 보입니다. 로컬은 DB를 다시 만들면 됩니다.

## Chat API (물어보기)

운영 값 조회·배치 비교·통계·KGMP 전문 지식 질문에 답합니다. 대화(thread)를 만든 뒤 그 대화에 질문하면
같은 요청에서 SSE로 답하고, 대화 맥락(이전 질문·지금 보는 배치·관심 배치·요약)은 서버가 관리합니다.

| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/chat/threads` | 대화 만들기 (201) `{"title": "...(선택)"}` |
| GET | `/api/v1/chat/threads/{thread_id}` | 다시 열기: 최근 대화, 지금 대상·관심 배치, 요약 여부, 답하는 중인지 |
| POST | `/api/v1/chat/threads/{thread_id}/messages` | 질문 → SSE |

```bash
THREAD=$(curl -s -b "$COOKIE_JAR" -X POST http://localhost:8000/api/v1/chat/threads \
  -H 'Content-Type: application/json' -d '{}' | jq -r .thread_id)

curl -N -b "$COOKIE_JAR" -X POST http://localhost:8000/api/v1/chat/threads/$THREAD/messages \
  -H 'Content-Type: application/json' \
  -d '{"message": "850번과 851번의 타정 수율을 비교해 줘"}'

# 같은 대화에 이어서 — 배치를 다시 말하지 않아도 850 기준 851 비교로 이어진다
curl -N -b "$COOKIE_JAR" -X POST http://localhost:8000/api/v1/chat/threads/$THREAD/messages \
  -H 'Content-Type: application/json' \
  -d '{"message": "그럼 평균 타정 압력은?"}'
```

```
event: status
data: {"type":"status","content":{"stage":1,"text":"질문을 이해하고 있어요","data":{}}}

event: delta
data: {"type":"delta","content":{"text":"851번 수율이 "}}

event: done
data: {"type":"done","content":{"answer":"...","intent":"compare","session":{"focus":{"batch_nos":["850","851"],"base_batch_no":"850",...},"interest_batches":[...],"summarized":false},"sources":[],"issues":[],"comparisons":[...],"run_id":"...","thread_id":"..."}}
```

- 스트림은 `done` 또는 `error` 한 건으로 끝납니다 (`[DONE]` 줄 없음). `done`을 받고 연결을 닫아도 서버는 그 턴을 끝까지 저장합니다.
- 한 대화 안에서 배치 질문과 규정 질문("수율 일탈은 규정상 어떻게 조사해?")을 섞어도 보던 배치가 유지되고,
  "지금까지 본 배치 모두 비교해 줘"처럼 여러 배치(다른 제품 포함)를 다룰 수 있습니다.
- RCA 보고서에 나온 과거 사례는 "717 사건의 근본원인과 실제로 수행한 CAPA는?"처럼 물으면 지난 사건(RCA 승인 뒤)의
  근본원인·조치 내용·수행일·유효성 판정으로 답합니다.
- 대화가 길어지면(`CHAT_MEMORY_MAX_TOKENS`) 최근 `CHAT_MEMORY_KEEP_TURNS`턴만 남기고 이전 대화를 자동으로 요약합니다.
- 재시작 뒤에도 대화를 이어 가려면 `AGENT_MEMORY_BACKEND=postgres`로 띄웁니다.
- `issues[].kind`로 없는 배치(`batch_not_found`)·범위 밖 배치·확인 못 한 번호(`batch_unchecked`)·측정값 누락(`missing_value`)·
  문헌 결과 없음(`no_documents`)·도구 실패(`tool_failed`)·근거 부족(`insufficient_evidence`)을 구별합니다.
- 에이전트·입력 오류(404/422), 남의 대화(404), 앞 질문에 답하는 중(409)은 스트림 전에 일반 JSON으로 응답합니다.

## Notifications API (알림)

수율 감지 모듈이 수율 일탈·이상 추세를 보내면 수신자별 알림을 저장하고, 접속 중인 수신자에게 SSE로 보냅니다.
개인 알림 조회·읽음·구독은 로그인 세션의 사람 ID를 사용합니다.

| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/notifications/yield-events` | 감지 결과 → 수신자별 알림 (201). 같은 배치·공정·유형은 다시 만들지 않음 |
| GET | `/api/v1/notifications` | 최신순 목록 + 미읽음 건수. 이전 알림은 응답의 `next_before_id`를 `before_id`로 |
| GET | `/api/v1/notifications/unread-count` | 종 배지 |
| POST | `/api/v1/notifications/{id}/read` | 지금 확인하기·대시보드에서 보기 (읽음은 처음 한 번만 기록) |
| GET | `/api/v1/notifications/events` | 새 알림 SSE (`Last-Event-ID`로 재연결하면 놓친 알림부터) |

```bash
curl -N -b "$COOKIE_JAR" "http://localhost:8000/api/v1/notifications/events" &

curl -s -X POST http://localhost:8000/api/v1/notifications/yield-events \
  -H 'Content-Type: application/json' \
  -d '{"notification_type": "수율 일탈", "order_id": 851, "step_no": 3, "yield_pct": 96.506}'
```

```
id: 3
event: notification
data: {"type":"notification","content":{"notification_id":3,"recipient_id":7,"type_label":"수율 일탈","title":"수율 일탈, Batch 851","popup_title":"Batch 851 수율 일탈","summary":"타정 수율 96.506, 하한 97.684 아래","read":false,"target":{"order_id":851,"batch_no":"851","step_no":3,"process_name":"타정","incident_id":1},"yield_detail":{"yield_pct":"96.506","yield_lower_limit":"97.684","shortfall":"1.178","unit":"%p",...},...},"unread_count":2}
```

- `target.incident_id`는 사건이 아직 없으면 null입니다. 배치를 열 때 부르는 읽음 응답에서 다시 확인합니다.
- 나중에 보기·알림 센터 닫기는 API를 부르지 않습니다 (알림 상태 유지).
- 수율 알림의 기본 수신자는 그 배치의 공정 엔지니어·품질 담당자입니다 (`recipient_ids`로 바꿀 수 있음).
- 진행 알림도 같은 목록·SSE로 갑니다. `target.report`가 열 보고서이고 `yield_detail`은 null입니다.
- Agent 작업이 끝나면 공정 엔지니어·품질 담당자 모두에게, 품질 담당자가 승인하면 공정 엔지니어에게만 보냅니다.

| 저장 유형 | 화면 이름 | 받는 사람 | 언제 | `target.report` |
|---|---|---|---|---|
| `수율 일탈`·`수율 이상` | 수율 일탈·이상 추세 | 공정 엔지니어·품질 담당자 | 감지 | `incident` |
| `RCA 완료` | RCA 보고서 작성 완료 | 공정 엔지니어·품질 담당자 | RCA Agent가 보고서를 다 씀 | `rca` |
| `RCA 승인` | RCA 보고서 승인 완료 | 공정 엔지니어 | 품질 담당자가 RCA 보고서를 승인 | `rca` |
| `CAPA 완료` | CAPA 분석 완료 | 공정 엔지니어·품질 담당자 | CAPA Agent가 CAPA 보고서를 다 씀 | `capa` |
| `CAPA 승인` | CAPA 분석 승인 완료 | 공정 엔지니어 | 품질 담당자가 CAPA를 승인 (조치 시작) | `capa` |
| `유효성 평가` | 조치 수행·유효성 평가 완료 | 공정 엔지니어·품질 담당자 | 조치가 모두 수행된 뒤 CAPA Agent가 유효성 평가 초안을 다 씀 | `effectiveness` |
| `CAPA 보고서 승인` | CAPA 보고서 승인 완료 | 공정 엔지니어 | 유효성 평가 뒤 품질 담당자가 CAPA 보고서를 승인 | `capa` |
| `완료보고서 승인` | 완료보고서 승인 완료 | 공정 엔지니어 | 품질 담당자가 완료보고서를 승인 (종결) | `completion` |

`RCA 보고서`·`CAPA 보고서`·`CAPA 수행 완료`·`완료 보고서`는 더 만들지 않습니다. 이미 저장된 알림만 목록에 나옵니다.

## Campaigns API (수율 대시보드)

수율 대시보드 상단 그래프에 필요한 값을 한 번에 돌려줍니다. 로그인이 필요합니다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/campaigns/active?product_code=13` | 제품의 운영 중인 캠페인과 그 안의 모든 배치 (타정 수율·하한·상한·상태) |

```json
{
  "product_code": "13",
  "product_name": "...",
  "campaigns": [
    {
      "campaign_id": 4, "campaign_no": "920013", "status": "운영 중",
      "started_at": "2026-11-24T08:54:00+09:00",
      "yield_lower_limit": "95.000", "yield_upper_limit": "100.000",
      "batch_count": 12, "measured_count": 2, "below_limit_count": 1, "needs_action": true,
      "batches": [
        {
          "order_id": 29, "batch_no": "851", "process_name": "타정",
          "work_start": "2026-11-25T08:53:00+09:00", "work_end": "2026-11-25T15:26:00+09:00",
          "yield_pct": "94.002", "yield_lower_limit": "95.000", "yield_upper_limit": "100.000",
          "state": "조치 필요", "incident_id": 2
        }
      ]
    }
  ]
}
```

- `state`: `조치 필요`(완료되지 않은 사건이 있음, 또는 상하한을 벗어났는데 사건이 없음), `종결`(사건이 모두 완료), `정상`,
  `현재 공정`(시작했고 수율 기록 전), `예정`(시작 전).
- 배치는 작업 시작순이고 시작 전 배치는 뒤에 옵니다. 기록되지 않은 수율은 `null`입니다.
- 운영 중인 캠페인이 없으면 `campaigns`가 빈 목록입니다. 없는 제품 코드는 404입니다.
- 과거 이력(`GET /api/v1/campaigns/history`)의 배치에도 같은 규칙의 `state`와 `incident_id`가 있습니다
  (타정이 끝난 배치만이라 `조치 필요`·`종결`·`정상`).
- 운영 여부는 `campaign.status`(`운영 중` / `종료`)입니다. 이 열이 없는 로컬 DB는 `docker compose down -v`(**데이터 삭제**) 후
  다시 만듭니다.

## Batches API (수율 대시보드 배치 카드)

그래프에서 배치를 눌렀을 때 열리는 카드의 값을 한 번에 돌려줍니다. 로그인이 필요하고 없는 배치는 404입니다.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/batches/851/card` | 공정별 진행 상태, 지금 볼 공정의 수율·상하한·양품 수, 같은 주성분 로트 배치 평균과의 비교 |

- `steps[].state`: `진행 중`(시작했고 끝나지 않음, 또는 완료되지 않은 사건이 있음), `완료`, `수행 전`.
  사건이 열린 공정 바로 다음의 `수행 전` 공정은 `on_hold: true`(화면의 "보류")입니다.
- `current`: 사건이 열린 공정 → 진행 중인 공정 → 수율이 기록된 마지막 공정 → 끝난 마지막 공정 순서로 고릅니다. 시작 전 배치는 `null`입니다.
- `min_good_qty` = 수율 기준 수량 × 하한 (올림), `short_qty` = 최소 양품 수 − 실제 양품 수 (0 이상). 기록이 없으면 `null`입니다.
- `lot_comparison`: 같은 제품·공정에서 **같은 주성분 로트**를 쓰고 수율이 기록된 다른 배치들의 평균입니다. 일탈 배치도 포함하며
  대상은 `batch_nos`, 항목별로 평균에 쓴 배치 수는 `n_used`입니다. 기록이 전혀 없는 항목은 빠지고, 대상 배치가 없으면 빈 목록입니다.
- 발생보고서 초안 보기·승인은 `incident.incident_id`로 `/api/v1/incidents/{incident_id}/report`, `…/approve`를 부릅니다.

## Reports API (보고서 관리)

배치(사건)별 발생보고서 → RCA → CAPA → 유효성 평가 → 완료보고서의 상세·편집·승인입니다. 모두 로그인이 필요하고,
저장·승인은 **그 배치의 담당자**(`incident_report.engineer_id` 공정 엔지니어 / `qa_id` 품질 담당자)만 할 수 있습니다.
상태 전이·권한 규칙은 [AGENTS.md](AGENTS.md)의 "Reports" 참고.

| Method | Path | 설명 |
|---|---|---|
| GET | `/api/v1/incidents` | 내가 담당한 사건 목록. 화면에는 `display_status`(7개). `display_status`·`status`·`incident_type`·`product_code`(여러 개), `pending_only`, `q`(문서·배치 번호), `sort`·`order`, `limit`·`offset` |
| GET | `/api/v1/incidents/summary` | 역할별 처리 대기 카드 (대기/전체) |
| GET | `/api/v1/incidents/events` | 목록 변경 SSE. `incidents` 이벤트를 받을 때마다 목록과 카드를 다시 조회 |
| GET | `/api/v1/incidents/{id}/lifecycle` | 수율 대시보드 단계(일탈 발생·RCA·CAPA·일탈 완료)·보고서 5종 상태·CAPA 요약 |
| GET · PATCH | `/api/v1/incidents/{id}/report` | 발생보고서 상세 · 부분 저장 (공정 엔지니어) |
| POST | `/api/v1/incidents/{id}/approve` | 발생보고서 승인 → RCA 자동 시작 (202, 시작 실패는 `rca_error`). RCA가 실패하면 다시 호출해 재분석 |
| GET · PATCH | `/api/v1/rca/{id}/report` | RCA 보고서 상세(칸별 editable·edited·locked) · 편집 (공정 엔지니어) |
| POST | `/api/v1/rca/{id}/report/submit` | 품질 담당자에게 보내기 |
| POST | `/api/v1/rca/{id}/report/approve` | RCA 승인 (품질 담당자) → CAPA 보고서 작성 중 |
| GET · PATCH | `/api/v1/capa/{id}` | CAPA 보고서 상세 · 편집 (품질 담당자, 초안이 없으면 404). CAPA 분석 화면의 조치 도출 이유(`rationale`)·유사 사례(`similar_cases`, 종결 사건의 CA·PA)·문서 근거(`document_evidence`, 검색 문서·문서 위치·원문 발췌)도 이 응답에 있다 |
| POST | `/api/v1/capa/{id}/approve` | CAPA 분석 승인 → CAPA 진행 중 (조치 시작) |
| GET | `/api/v1/capa/{id}/actions` · `/actions/{action_id}` | 조치 이행 기록 (`CA-R1-01` 등) |
| GET · PATCH | `/api/v1/capa/{id}/effectiveness` | 유효성 평가 보고서 (수율 차트·지표 카드·근거·평가) · 임시 저장 (품질 담당자) |
| POST | `/api/v1/capa/{id}/effectiveness/approve` | 유효성 평가 승인 → 완료보고서 작성 중 |
| POST | `/api/v1/capa/{id}/report/approve` | CAPA 보고서 승인 (유효성 평가 승인 뒤, 품질 담당자). 사건 상태는 그대로. 버튼은 CAPA 보고서의 `can_approve_report`, 승인 일시는 `report_approved_at` |
| POST | `/api/v1/capa/{id}` | CAPA Agent 다시 시작 (실패했을 때, 품질 담당자) |
| GET · PATCH | `/api/v1/completion/{id}` | 완료보고서 상세 · QA 검토 편집 |
| POST | `/api/v1/completion/{id}/approve` | 작성 완료 → 사건 종결. CAPA 보고서 승인 전이면 409 `capa_report_pending` |

- 사람이 승인하는 곳은 발생보고서(공정 엔지니어), RCA 보고서(작성 완료: 공정 엔지니어, 승인: 품질 담당자),
  CAPA 분석·유효성 평가·CAPA 보고서·완료보고서(품질 담당자)입니다. RCA·CAPA 계획·유효성 평가 초안은 Agent가 자동으로 씁니다.
  유효성 평가 의견은 품질 담당자가 쓰고, 품질 담당자가 먼저 저장한 값은 Agent가 덮어쓰지 않습니다.
- CAPA 분석 승인(`/capa/{id}/approve`) 뒤에는 조치 수행을 기다립니다. 모든 조치의 `actual_done_date`(또는 `status='완료'`)가 채워지면
  서버가 최대 30초 안에 조치를 `완료`로 바꾸고 유효성 평가 초안을 시작합니다. 남은 조치가 있으면 평가 시작·승인은 409입니다.
- 목록의 `display_status`는 저장된 상태 `status` 9개를 화면용 7개로 묶은 값입니다.

  | `display_status` | `status` |
  |---|---|
  | 발생 보고서 검토 중 | 발생보고서 작성 중, 발생보고서 확인 중 |
  | RCA 진행 중 | RCA 진행 중 |
  | RCA 보고서 검토 중 | RCA 보고서 작성 중, RCA 보고서 검토 중 |
  | CAPA 보고서 검토 중 | CAPA 보고서 작성 중 |
  | CAPA 진행 중 | CAPA 진행 중 |
  | 완료 보고서 검토 중 | 완료보고서 작성 중 |
  | 완료 | 완료 |

- 목록을 새로고침 없이 갱신하려면 `GET /api/v1/incidents/events`를 구독합니다. 연결 직후(재연결 포함) 1번, 이후 내 목록이 바뀔 때마다
  `event: incidents` / `data: {"type":"incidents"}`가 옵니다. 10분마다 닫히며 EventSource가 자동으로 재연결합니다.
- 저장(`PATCH`)은 바꿀 칸만 보냅니다. 보낸 칸 중 바뀐 칸만 씁니다. **승인·발송(`POST`)은 body가 없습니다.**
- 보고서는 사건마다 최신본 하나만 저장합니다. 응답의 `updated_at`은 사건의 최근 갱신 일시(표시용)이며 요청에 보내지 않습니다.
- 오류: 401 미로그인, 403 역할·담당자 아님, 404 없는 사건·보고서, 409 상태가 맞지 않음·중복 승인,
  422 입력 오류·필수 칸 누락(body `missing_fields`).
- RCA 실패: 승인은 RCA를 시작하고 바로 202를 주므로, 분석 실패는 `GET /api/v1/rca/{id}/events`(SSE)의
  `run.status`가 `failed`·`cancelled`인지로 압니다. 이때 승인 API에 같은 요청을 다시 보내면 RCA만 다시 시작합니다.
  실행 중이면 409 `rca_running`이므로 진행 화면으로 연결합니다. 원인이 남아 있으면 또 실패하므로 자동으로 반복 호출하지 않습니다.
- 사건마다 `engineer_id`·`qa_id`가 있어야 합니다 (비어 있으면 아무도 저장·승인할 수 없음).

## Test / Lint

```bash
uv run pytest            # Docker가 켜져 있으면 testcontainers로 postgres:18을 띄워 DB 통합 테스트까지 실행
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
├── api/              # [Presentation] 라우터, 의존성(deps.py), 예외→HTTP 매핑(errors.py), SSE 형식(sse.py)
│   ├── health.py     # GET /health
│   └── v1/
│       ├── router.py # /api/v1 하위 도메인 라우터 등록
│       ├── agents.py # /api/v1/agents
│       ├── batches.py   # /api/v1/batches (수율 대시보드 배치 카드)
│       ├── campaigns.py # /api/v1/campaigns (수율 대시보드 상단 그래프)
│       ├── chat.py   # /api/v1/chat/threads (대화, 질문 SSE)
│       ├── notifications.py # /api/v1/notifications (알림 생성·목록·읽음·SSE)
│       ├── rca.py    # /api/v1/rca (실행·진행·결과, RCA 보고서)
│       ├── incidents.py # /api/v1/incidents (보고서 목록·변경 SSE·카드·라이프사이클, 발생보고서)
│       ├── capa.py   # /api/v1/capa (CAPA 보고서, 조치 이행 기록, 유효성 평가)
│       ├── capa_agent.py # POST /api/v1/capa/{id} (CAPA Agent 다시 시작)
│       ├── completion.py # /api/v1/completion (완료보고서, 사건 종결)
│       └── products.py # /api/v1/products
├── services/         # [Business] 도메인 로직
├── agents/           # [Agent] LangGraph 레지스트리, 대화 메모리, 메시지 변환
├── repositories/     # [Data Access] DB 쿼리 (AsyncSession은 여기서만)
├── models/           # ORM 모델 46개 (data/schema.sql을 따름)
├── schemas/          # Pydantic 요청/응답 DTO
└── db/               # Base, Database(engine / 요청 단위 세션)
data/schema.sql         # PostgreSQL DDL 정본
compose.yaml          # 로컬 postgres:18
tests/
└── db/               # DB 통합 테스트 (testcontainers)
```

요청 흐름: `api` → `services` → `repositories` → `db/models` / `services` → `agents`

새 에이전트 추가 방법은 [AGENTS.md](AGENTS.md#agents--langgraph) 참고.
