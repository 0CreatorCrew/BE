# 제약 공정 수율 일탈 분석·관리 AI 서비스 · BE

![python](https://img.shields.io/badge/python-3.12-blue)
![fastapi](https://img.shields.io/badge/FastAPI-009688)
![langgraph](https://img.shields.io/badge/LangGraph-OpenAI-1C3C3C)
![postgresql](https://img.shields.io/badge/PostgreSQL-18-4169E1)
![qdrant](https://img.shields.io/badge/Qdrant-dense-DC244C)

타정 수율 일탈이 감지되면 발생보고서, 근본원인 분석(RCA), 시정·예방조치(CAPA), 유효성 평가, 완료보고서까지 이어지는 업무를 처리하는 API 서버입니다. 보고서 초안은 Agent가 쓰고, 승인은 공정 엔지니어와 품질 담당자가 합니다.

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
| `SEED_ENGINEER_PWD_HASH`·`SEED_QA_PWD_HASH` | 시연 데이터 적재가 오류로 중단됨 | 시연 계정의 비밀번호 해시. [실행 4](#4-시연-데이터-적재)에서 만듭니다 |
| `SESSION_SECRET` | 로컬은 재시작할 때마다 다시 로그인. dev·prod는 필수 | 세션 서명 키 (무작위 32자 이상, 모든 워커에 같은 값) |

<details>
<summary>그 밖의 설정</summary>

| 키 | 기본값 | 용도 |
|---|---|---|
| `APP_ENV` | `local` | `local`·`dev`·`prod`. 시연 API와 LangSmith 내용 숨김에 영향 |
| `CORS_ORIGINS` | `["http://localhost:3000"]` | API를 부를 프런트엔드 주소 (JSON 배열) |
| `DEFAULT_MODEL` | `.env.example` 참고 | Agent가 쓰는 LLM. 바꾸면 서버 재시작 |
| `MODEL_LIGHT`·`MODEL_STANDARD`·`MODEL_TOOL`·`MODEL_HEAVY`, `MODEL_*_REASONING_EFFORT`, `MODEL_TASK_OVERRIDES` | 비움 (= `DEFAULT_MODEL`) | 작업 등급별 모델. [모델 조합 비교](#모델-조합-비교)로 정합니다 |
| `MODEL_PRICING`·`LLM_MAX_RETRIES` | `.env.example` 참고 | 실행 로그의 추정 비용 단가(USD / 1M 토큰), LLM 오류 재시도 횟수 |
| `AGENT_MEMORY_BACKEND` | `memory` | `postgres`로 두면 재시작 뒤에도 대화가 이어집니다 |
| `LOG_LEVEL`·`LOG_FORMAT` | `INFO`·`text` | 배포는 `json` |
| `RCA_*`·`CAPA_*`·`CHAT_*` | | 도구 호출 한도, 동시 실행 수, 실행 시간 제한, 대화 요약 기준 |
| `NOTIFICATION_POLL_SECONDS`·`INCIDENT_POLL_SECONDS` | | SSE 갱신 주기 |
| `QDRANT_COLLECTION_*`·`*_SEARCH_MIN_SCORE` | `capa_kgmp`·`capa_sop`·`capa_reason` | 검색할 별칭과 최소 유사도 |
| `EMBEDDING_*` | | 임베딩 모델 위치와 스레드 수 |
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
| 716·717·718 (제품 17) | 144 (종료) | 717은 발생부터 종결까지 끝난 일탈 사건 (2026년 8~9월) |
| 850 (제품 13) | 920013 (운영 중) | 시연 배치 851·852의 비교 기준. 2026년 12월 10일 타정 (시연 전날) |
| 851~861 (제품 13) | 920013 (운영 중) | **예정 배치** — 제조지시·공정 기준만 있고 기록이 없다. 캠페인은 850~861 12배치, 지시일은 12월 10일~20일. 851·852는 시연 API가 기록을 채운다 |
| 704~715 (제품 17), 838~849 (제품 13) | 143, 920012 (종료) | RCA 통계 비교용 과거 배치 24개 (합성, 기준 배치와 같은 주성분 로트) |

주성분 로트는 `AP13-2611-001`·`AP17-2607-001`(주성분 + 제품 코드 + 입고 연월 + 일련번호), 타정 설비는 `TP-01 회전식 타정기`입니다.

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

각 단계의 호출과 결과는 [Swagger 진행](#swagger에서-직접-진행) 표와 같습니다. 다른 점은 다음과 같습니다.

- `pro`와 `qa`로 동시에 로그인해 두고, Agent가 일하는 동안 5초마다 상태를 조회합니다. 오류가 나거나 대기 시간을 넘기면 멈추고 `중단` 줄을 출력합니다.
- 시작할 때 851(과 852)을 지웁니다. 자세한 범위는 [다시 시작하기](#다시-시작하기)를 봅니다.
- 평가 의견과 완료보고서에 넣는 문구는 스크립트에 고정되어 있습니다.
- 3·7·16번(보고서 확인, 과거 사례 질문)은 하지 않습니다.

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--base-url` | `http://localhost:8000` | 서버 주소. localhost가 아니면 실행하지 않습니다 (시연 API가 데이터를 지웁니다) |
| `--out` | `scripts/out/<날짜-시각>/` | 결과 JSON을 남길 폴더 (git에 올라가지 않음) |
| `--pro-id`·`--qa-id` | `pro`·`qa` | 로그인 ID. 비밀번호는 환경변수 `DEMO_PRO_PASSWORD`·`DEMO_QA_PASSWORD`로만 받습니다 |
| `--rca-timeout`·`--capa-timeout`·`--eval-timeout` | 600·600·300초 | 각 Agent를 기다리는 최대 시간. 서버의 RCA 제한(`RCA_RUN_TIMEOUT_SECONDS`)은 900초라, RCA가 느리면 900으로 늘립니다 |
| `--chat` | 끔 | 단계마다(851 적재, RCA 끝, RCA 발송, CAPA 진행, 유효성 평가 초안, 종결) 두 계정으로 물어보기 질문을 하고 답을 검사합니다. 질문 표는 [scripts/chat_scenario.py](scripts/chat_scenario.py), 답은 `chat.json` |
| `--chat-runs` | 3 | `--chat` 질문마다 반복 횟수. 모든 회차가 맞아야 PASS입니다 |

```bash
uv run python scripts/demo_scenario.py --out /tmp/run1 --rca-timeout 900
```

### 스크립트가 실행하는 기능

스크립트는 승인과 저장만 하고, 그 사이의 초안 작성은 서버의 Agent가 합니다. 실행하면 아래 순서로 처리되고, 단계마다 API 응답이 `--out` 폴더에 JSON으로 남습니다.

| 단계 | 스크립트가 하는 일 | 서버가 하는 일 | 결과 파일에서 볼 값 |
|---|---|---|---|
| 1. 일탈 감지 | 851 삭제 후 적재 (`pro`) | CSV로 배치 기록을 만들고 수율을 판정해, 발생보고서 초안과 `수율 일탈` 알림 생성 | `load.json`: 수율, 하한, 판정(`judgment`), `incident_id` |
| 2. RCA | 발생보고서 승인 (`pro`) | RCA Agent가 6M 가설 → 가설별 5 Why → 수율과의 관계 검정 → 원인 우선순위 순으로 분석 | `rca.json`: 원인 후보(`cause_candidates`), 영향 인자(`factors`), `five_whys`, 유사 사례 |
| 3. RCA 검토 | RCA 보고서 발송 (`pro`) → 승인 (`qa`) | 사건 상태를 바꾸고 CAPA Agent 시작 | `rca_report.json`: 발송한 RCA 보고서 |
| 4. CAPA | 초안이 나올 때까지 대기 | CAPA Agent가 원인마다 CA·PA와 평가 계획을 쓰고 SOP·KGMP 근거를 붙임 | `capa.json`: 조치(`sections.plan.actions`), 문서 근거(`document_evidence`), 과거 종결 사건(`similar_cases`) |
| 5. 조치 수행 | CAPA 승인 (`qa`) → 조치 수행 (`pro`) | 모든 CA·PA에 수행일·증빙을 기록하고, 조치 후 배치 852를 적재한 뒤 유효성 평가 시작 | `actions_performed.json`: 수행한 조치(`actions`), 852 수율(`loaded_batch`) |
| 6. 유효성 평가 | 초안을 기다렸다가 평가 의견 저장·승인 (`qa`) | 851과 852의 수율을 비교해 종합 판정과 근거 요약 초안 작성. 승인하면 완료보고서 초안 생성 | `effectiveness_draft.json`(승인 전), `effectiveness.json`(승인 후): 수율 차트, 지표 변화(`metrics`), 판정(`review`) |
| 7. 종결 | CAPA 보고서 승인 → 완료보고서 저장·승인 (`qa`) | 사건을 `완료`로 바꿈. 이후 보고서는 읽기 전용 | `capa_final.json`, `completion.json`: 발생부터 QA 검토까지 모은 최종 보고서 |
| 8. 알림 확인 | 두 계정의 알림 조회 | 단계마다 담당자에게 보낸 알림을 돌려줌 | `notifications_pro.json`, `notifications_qa.json` |

실행하는 동안 터미널에는 경과 시간, 계정, 단계가 한 줄씩 나옵니다. `<…>`는 실행마다 달라지는 값입니다.

```text
[<초>s] pro 851 적재 — 사건 <id>, 수율 94.002%
[<초>s] pro 발생보고서 승인 → RCA 시작
[<초>s] pro RCA 완료 — <걸린 초>초
[<초>s] pro RCA 보고서 발송
[<초>s] qa  RCA 보고서 승인 → CAPA 시작
[<초>s] qa  CAPA 보고서 초안 — 조치 <n>건
[<초>s] qa  CAPA 승인 → CAPA 진행 중
[<초>s] pro 조치 수행 (CA·PA) — CA-R1-01, PA-R1-01, …, 평가 시작=True
[<초>s] pro 852 적재 (조치 후 배치) — 수율 <수율>%, 범위 내
[<초>s] qa  유효성 평가 초안 — 효과적
[<초>s] qa  유효성 평가 승인 → 완료보고서 작성 중
[<초>s] qa  CAPA 보고서 승인
[<초>s] qa  완료보고서 승인 — 완료
[<초>s] -   종결 — 사건 <id>
```

실시간 알림·진행(SSE), 보고서 본문 편집, 수율 대시보드는 스크립트가 부르지 않습니다. 물어보기는 `--chat`을 줄 때만 묻습니다. 물어보기와 RCA 진행(SSE)은 [Swagger 진행](#swagger에서-직접-진행)의 7번과 5번에서 확인합니다.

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

산출물 폴더에는 [단계별 응답 파일](#스크립트가-실행하는-기능)과 `timeline.json`(단계별 경과 시간), `checks.json`(검사 결과)이 남습니다. 프롬프트를 바꾸기 전과 후에 한 번씩 실행해 같은 이름의 파일을 비교하면 달라진 점을 볼 수 있습니다.

### 모델 조합 비교

LLM을 부르는 곳(작업)마다 등급이 있고, 등급별 모델은 `.env`의 `MODEL_*`로 정합니다. 네 기준으로 조합을 비교해 기본 배정을 고릅니다.

| 등급 | 작업 | 우선하는 기준 |
|---|---|---|
| `light` | 물어보기 질문 이해·대화 요약 | 응답 속도·비용 |
| `standard` | 물어보기 답 작성, RCA 원인 묶기 | 균형 |
| `tool` | 물어보기 조회, RCA 5 Why 조사·정리, CAPA 조사·초안 | 도구 호출 정확도 |
| `heavy` | RCA 가설·판정·보고서 | 업무 난이도(품질) |

1. 서버를 JSON 로그로 띄우고 로그를 파일로 남깁니다. 조합마다 `.env`의 `MODEL_*`를 바꾸고 서버를 다시 띄웁니다.

   ```bash
   LOG_FORMAT=json uv run uvicorn app.main:app 2>&1 | tee /tmp/server.log
   ```

2. 조합마다 시나리오를 3번 실행합니다. 같은 조합은 같은 `--label`을 씁니다. 처음은 지금 설정(모두 `DEFAULT_MODEL`)으로 기준값을 잽니다.

   ```bash
   uv run python scripts/demo_scenario.py --chat --server-log /tmp/server.log --label default --out scripts/out/default-1
   ```

   실행 폴더에 `metrics.json`이 남습니다: 에이전트·작업별 시간과 토큰, 추정 비용(`MODEL_PRICING`), 툴 오류율, 구조화 출력 실패, RCA 근거 인정률(인용한 근거 중 실제 성공한 툴 호출을 가리킨 비율), CAPA 초안 검증 거부 수, 챗봇 정답률·TTFT P95.

3. 조합끼리 비교합니다. 수치는 회차 중앙값입니다. 기준 조합 대비 아래를 모두 만족하면 `기본 배정 후보`로 나옵니다.
   - 품질: 시나리오 검사가 모든 회차 PASS, 챗봇 정답률이 기준 이상
   - 도구 정확도: 툴 오류율·CAPA 거부가 기준 이하, RCA 근거 인정률이 기준 이상
   - 속도: 챗봇 TTFT P95·RCA 실행 시간이 기준 이하
   - 비용: 기준보다 낮음

   ```bash
   uv run python scripts/compare_models.py scripts/out/default-* scripts/out/light-*
   ```

### Swagger에서 직접 진행

스크립트가 통과했다면 Swagger(<http://localhost:8000/docs>)에서 같은 흐름을 한 단계씩 해 봅니다. 화면을 만들거나 시연을 리허설할 때 이 순서를 따릅니다.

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
| 14 | `qa` | 유효성 평가 저장·승인 | `PATCH /api/v1/capa/{id}/effectiveness` → `POST …/effectiveness/approve` | `{"review_opinion": "조치 후 852 수율 98.3% 회복, 재발 없음"}` | 사건 `완료보고서 작성 중` |
| 15 | `qa` | CAPA 보고서 승인 | `POST /api/v1/capa/{id}/report/approve` | 없음 | `pro`에게 `CAPA 보고서 승인 완료` 알림. 사건은 `완료보고서 작성 중` 그대로, 완료보고서 `can_approve` = true |
| 16 | `qa` | 완료보고서 확인 | `GET /api/v1/completion/{id}` | 없음 | 유효성 평가 결과가 들어간 초안 (`CR-…`). 빈 필수 칸은 `missing_fields`(`final_disposition`·`qa_review_comment`) |
| 17 | `qa` | 완료보고서 저장 | `PATCH /api/v1/completion/{id}` | `{"final_disposition": "출하 승인", "qa_review_comment": "조치 후 852 수율 98.3% 회복 확인"}` | `missing_fields` = `[]`. `final_disposition`은 `출하 승인`·`폐기`·`재가공` 중 하나 |
| 18 | `qa` | 완료보고서 승인 | `POST /api/v1/completion/{id}/approve` | 없음 | `완료` (종결), `pro`에게 `완료보고서 승인 완료` 알림 |

끝나면 851 알림은 `pro` 8건(수율 일탈 + 진행 알림 7종), `qa` 4건(수율 일탈 + Agent 작업 완료 3종)입니다.

- 12번은 사건 담당자라면 `pro`·`qa` 누구나 부를 수 있습니다. 조치 담당은 `pro`입니다.
- 852를 먼저 `POST /api/v1/demo/batches/852`로 넣었다면 12번은 그 배치를 그대로 씁니다.

### curl로 시연 API만 호출

화면(FE)에서 승인하면서 시연할 때는, 화면에 없는 배치 적재와 조치 수행만 터미널에서 호출합니다. 같은 터미널에서 순서대로 실행합니다.

먼저 로그인해 쿠키를 저장합니다. `204`가 나오면 성공입니다.

```bash
B=http://localhost:8000/api/v1
J=/tmp/demo-cookie.txt
curl -s -o /dev/null -w '%{http_code}\n' -c $J -X POST $B/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"login_id": "pro", "password": "<pro 비밀번호>"}'
```

851 배치를 적재하고 사건 ID를 저장합니다. 이미 적재되어 있으면 409가 나오므로 `curl -s -b $J -X DELETE $B/demo/batches/851`로 지우고 다시 합니다.

```bash
# 851 배치 적재 API 호출
curl -s -b $J -X POST $B/demo/batches/851 | tee /tmp/851.json; echo
ID=$(python3 -c 'import json;print(json.load(open("/tmp/851.json"))["incident_id"])'); echo "incident_id=$ID"
```

화면에서 발생보고서 승인 → RCA 보고서 작성 완료·승인 → CAPA 분석 승인까지 진행해 사건이 `CAPA 진행 중`이 되면 조치를 수행합니다. 그 전에 부르면 404(CAPA 보고서 없음)나 409가 나옵니다.

```bash
# 시정 및 예방 조치 수행 API 호출 (조치 후 배치 852도 적재)
curl -s -b $J -X POST $B/demo/capa/$ID/actions; echo
```

이후 유효성 평가 초안이 자동으로 작성되고, 나머지 승인은 화면에서 합니다.

### 다시 시작하기

`DELETE /api/v1/demo/batches/851`을 부른 뒤 Swagger 표의 2번부터 합니다. 851·852의 기록과 그 배치에서 생긴 알림·보고서를 모두 지우고, 실행 중인 RCA·CAPA도 멈춥니다. 제조지시·공정 기준은 남아 851·852가 다시 **예정 배치**가 됩니다 — 수율 대시보드의 캠페인은 배치 수·순서가 그대로입니다. `dump.sql`로 넣은 데이터는 남습니다.

적재(`POST /api/v1/demo/batches/{851|852}`)도 새 제조지시를 만들지 않고 예정 제조지시를 채웁니다 (`order_id`·캠페인·지시일 그대로).

적재한 배치의 일시(타정 시작·종료, 제조완료일, 관측·IPC 시각, 발생 시각 등)는 모두 **적재 시각 기준**입니다. 타정 종료가 적재한 시각이고, 시작·중간 기록은 CSV의 간격 그대로 그 앞에 찍힙니다. 같은 타정기라 852의 타정 시작이 851 타정 종료보다 이르면(851 직후 852를 적재하면) 852는 851 종료 1분 뒤에 타정을 시작한 것으로 찍힙니다.

### 문제 해결

| 증상 | 원인과 해결 |
|---|---|
| `pro 로그인 실패 (401)` | 비밀번호가 seed할 때 넣은 해시와 맞지 않습니다. seed는 다시 실행해도 기존 데이터를 바꾸지 않으므로, 해시를 바꿨다면 `docker compose down -v` 후 DB와 seed를 다시 만듭니다 |
| `/demo/... → 404` | `APP_ENV`가 `prod`면 시연 API가 없습니다. `local`·`dev`로 서버를 다시 띄웁니다 |
| `rca 600초 안에 끝나지 않음` | LLM 응답이 느립니다. `--rca-timeout`을 늘리거나 서버 로그에서 RCA 진행을 확인합니다 |
| `rca 실패: …`·`rca 시작 실패: …` | 서버 로그에서 `agent run finished`와 오류를 찾습니다. `OPENAI_API_KEY`·`DEFAULT_MODEL`을 확인합니다 |
| CAPA 단계에서 대기 시간 초과 | `.env`에 `QDRANT_URL`·`QDRANT_API_KEY` 값이 들어 있는지, 서버 로그에 문서 검색 오류가 있는지 확인합니다 |

실패한 요청의 서버 로그는 [로그](#로그)의 `X-Request-ID`로 찾습니다.

## 배경

수율 일탈 하나를 종결하려면 보고서 5종을 순서대로 쓰고 승인받아야 합니다. 원인을 찾을 때는 배치 기록과 과거 배치를 비교해야 하고, 조치를 세울 때는 KGMP와 사내 SOP를 근거로 대야 합니다. 이 서버는 감지부터 종결까지의 상태를 한곳에서 관리합니다.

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
- RCA Agent: 6M 가설마다 5 Why로 원인을 좇고, 수율과의 통계 관계(Spearman·Mann-Whitney, Holm 보정)를 확인해 우선순위를 매깁니다. 진행 상황은 SSE로 볼 수 있습니다.
- 근거 검증: 5 Why와 CA·PA의 근거는 이번 실행에서 성공한 도구 호출만 인정합니다. 확인된 근거가 없으면 `추정`으로, 입력에 없는 수치는 "Agent 제안 수치"로 표시합니다.
- CAPA Agent: 채택 원인(R1, R2 …)마다 CA·PA 초안과 유효성 평가 계획을 씁니다. 근거는 사내 SOP를 먼저, KGMP를 보강용으로 검색합니다.
- 유효성 평가: 조치가 모두 수행되면 조치 후 배치로 초안을 씁니다. 판정(유효·미흡·판단 보류)은 규칙으로 정하고 LLM은 설명만 씁니다.
- 물어보기 (Chat): 배치 값 조회, 배치 비교, 통계, KGMP·SOP 질문, 과거 사건의 원인과 조치, 원인이 비슷한 다른 배치의 사건을 한 대화에서 묻습니다. 답은 SSE로 나옵니다.
- 수율 대시보드: 운영 중인 캠페인의 배치별 수율, 배치 카드(공정별 상태, 같은 주성분 로트 평균과의 비교)를 돌려줍니다.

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

## API

전체 목록은 Swagger(<http://localhost:8000/docs>), 자세한 동작과 예시는 [docs/API.md](docs/API.md)에 있습니다. 모든 경로 앞에 `/api/v1`이 붙습니다.

| 경로 | 하는 일 |
|---|---|
| `/auth` | 로그인·로그아웃 |
| `/campaigns` · `/batches` | 수율 대시보드, 과거 이력 |
| `/incidents` | 사건 목록, 발생보고서 |
| `/rca` | 근본원인 분석, RCA 보고서 |
| `/capa` | CAPA 보고서, 유효성 평가 |
| `/completion` | 완료보고서, 사건 종결 |
| `/notifications` | 알림 |
| `/chat` | 물어보기 |
| `/demo` | 시연 배치 적재·조치 수행 (local·dev) |

### 공통 규칙

- **로그인**: 세션 쿠키를 쓰고 8시간 유지됩니다. 다른 주소의 프런트엔드는 `CORS_ORIGINS`에 등록하고, fetch에 `credentials: "include"`, EventSource에 `withCredentials: true`를 넣습니다.
- **시각**: 모두 한국 시간이고 `+09:00`이 붙습니다.
- **오류**: `detail`은 화면에 그대로 보여 줄 수 있는 한국어 문장입니다.

| 코드 | 뜻 |
|---|---|
| 401 · 403 | 로그인 필요 · 역할이 다르거나 그 배치의 담당자가 아님 |
| 404 | 없는 사건·보고서·대화 |
| 409 | 지금 상태에서 할 수 없음 (원인은 `code`) |
| 422 | 입력 오류(`errors`) 또는 필수 칸 누락(`missing_fields`) |

### 실시간 (SSE)

| 경로 | 받는 것 | 끝 |
|---|---|---|
| `GET /rca/{id}/events` | RCA 진행 상태 전체 | `[DONE]` |
| `GET /notifications/events` | 새 알림 | 계속 (10분마다 자동 재연결) |
| `GET /incidents/events` | 목록이 바뀌었다는 신호. 받으면 목록을 다시 조회 | 계속 (10분마다 자동 재연결) |
| `POST /chat/threads/{thread_id}/messages` | 물어보기 답변 | `done` 또는 `error` |

## Directory Structure

```
app/
├── main.py              # 앱 생성, 라우터 등록, lifespan (DB·Qdrant·임베딩 준비)
├── core/                # 설정, 예외, LLM·임베딩, 통계(stats/), 로깅
├── api/                 # 라우터, 의존성, 오류 매핑, SSE 형식
│   └── v1/              # 영역별 라우터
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
scripts/demo_scenario.py # 시연 순서 자동 실행 (--server-log: 모델 지표)
scripts/compare_models.py # 모델 조합 비교 (metrics.json)
k8s/                     # 배포 매니페스트
tests/                   # 단위·Agent·통계·벡터 검색·DB 통합 테스트, load/ (k6 부하 테스트)
compose.yaml             # 로컬 postgres:18, seed
Dockerfile
openapi.json
AGENTS.md                # 코드 규칙, Agent 그래프, 상태 전이
```

## DB 관리

스키마 정본은 [data/schema.sql](data/schema.sql)입니다 (ERDCloud [ERD261123](https://www.erdcloud.com/d/cw6cACeMK35PEp39Z) 기준). `ALTER` 스크립트는 두지 않고, 스키마가 바뀌면 DB를 다시 만듭니다.

로컬에서 다시 만들 때는 `docker compose down -v && docker compose up -d`(**데이터 삭제**), RDS는 [RDS 만들기](#rds-만들기)를 따릅니다.

스키마를 바꿀 때는 ERDCloud → `data/schema.sql` → `app/models/` 순서로 고치고 `uv run pytest tests/db`로 SQL과 ORM이 맞는지 확인합니다.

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

DB 스키마는 자동으로 바뀌지 않습니다. 스키마가 바뀐 변경은 배포에 맞춰 [RDS를 다시 만듭니다](#rds-만들기).

### 배포 환경

| 항목 | 내용 |
|---|---|
| 클러스터 | EKS `skala-pg` (ap-northeast-2), 네임스페이스 `p8-3` |
| 주소 | `https://p8-3.skala-ai.com`. 허용된 망에서만 열립니다. `/api`·`/health`는 백엔드로, 나머지는 프런트엔드로 갑니다 (Ingress는 FE 저장소의 `k8s/ingress.yaml`) |
| 이미지 | ECR `teams/p8-3/app`, 꼬리표 `backend-<커밋 SHA>` |
| AWS 인증 | GitHub OIDC로 IAM 역할을 빌립니다. 저장소에 AWS 키를 두지 않습니다 |
| DB | RDS(PostgreSQL). 클러스터 안에서만 접속됩니다 ([RDS 접속](#rds-접속)) |
| Pod 구성 | 컨테이너 2개: `backend`(API 서버), `logship`(로그 전달) |

### 워크플로

| 파일 | 실행 시점 | 하는 일 |
|---|---|---|
| [ci.yml](.github/workflows/ci.yml) | 모든 PR, `develop`·`release`·`main` push | ruff, 포맷 검사, pytest |
| [release-source-check.yml](.github/workflows/release-source-check.yml) | `release`·`main`으로 가는 PR | `develop`에서 올린 PR만 통과 |
| [secret-scan.yml](.github/workflows/secret-scan.yml) | 모든 push, PR | 소스와 Git 이력에 비밀값이 있는지 검사 |
| [deploy.yml](.github/workflows/deploy.yml) | `main` push | 이미지 빌드 → ECR → EKS 적용 |
| `create-jira-issue.yml`·`sync-jira-issue.yml`·`link-pr-issue.yml` | 이슈를 열거나 고치거나 닫을 때, PR을 열 때 | 이슈를 Jira에 등록하고 PR과 연결. Jira를 부르는 두 워크플로는 저장소 Secret `JIRA_USER_EMAIL`·`JIRA_API_TOKEN`을 씁니다 |

`deploy.yml`은 아래 순서로 실행됩니다.

1. [k8s/render_backend.py](k8s/render_backend.py)로 `k8s/backend.yaml`에 빠진 값이 없는지 확인
2. AWS 역할을 빌려 ECR에 로그인
3. 이미지 빌드 후 push (같은 커밋의 이미지가 이미 있으면 그대로 사용)
4. `render_backend.py`가 `backend.yaml`에 이미지 주소를 채우고 `kubectl apply`
5. `kubectl rollout status`로 교체가 끝날 때까지 대기 (최대 600초)
6. 성공·실패와 관계없이 Pod 상태와 최근 사건 출력

`k8s/backend.yaml`은 이미지 자리가 비어 있어 그대로 `kubectl apply` 하지 않습니다.

### 배포 순서

1. 기능 PR을 `develop`에 합칩니다.
2. `develop` → `main` PR을 올립니다. 제목은 `[Release] vX.Y.Z`입니다.
3. **Create a merge commit**으로 합칩니다. Squash로 합치면 `main`과 `develop`의 이력이 갈라져 다음 릴리스 PR에서 충돌이 납니다.
4. `main`에 push되면 `deploy.yml`이 실행됩니다.

릴리스 PR에서 충돌이 나면 `main`을 `develop`에 병합하는 PR을 먼저 합친 뒤 릴리스 PR을 다시 올립니다.

### 자체 실행기

`deploy.yml`은 GitHub이 제공하는 실행기가 아니라 자체 실행기(`runs-on: self-hosted`)에서 돕니다. 클러스터에 접속할 수 있는 망 안의 컴퓨터여야 합니다.

| 항목 | 내용 |
|---|---|
| 필요한 도구 | Docker(`linux/amd64` 빌드), AWS CLI, kubectl, Python 3 |
| 등록 | 저장소 Settings → Actions → Runners → New self-hosted runner의 안내를 따릅니다 |
| 실행 | 실행기 폴더에서 `./run.sh`. 컴퓨터를 다시 켜면 직접 다시 실행합니다 |
| 꺼져 있을 때 | 배포 작업이 대기(Queued) 상태로 남고, 실행기를 켜면 이어서 실행됩니다. 24시간 넘게 대기하면 GitHub이 실패로 처리하므로 그때는 다시 실행(Re-run)합니다 |
| 주의 | 등록 토큰과 실행기 폴더의 `.credentials`·`.runner` 파일은 공유하지 않습니다. 공개 저장소이므로 외부 기여자 PR의 워크플로 실행 승인(Approve and run)은 내용을 확인한 뒤에만 누릅니다 |

### kubectl 접속

아래 절의 `kubectl` 명령은 팀 네임스페이스 계정으로 실행합니다. 배포 워크플로가 쓰는 IAM 역할과는 다른 계정입니다.

- 접속 파일(kubeconfig)은 클러스터 운영 포털에서 받습니다. 안에 든 Token은 주기적으로 바뀌므로 `Unauthorized`가 나오면 다시 받습니다.
- 이 계정은 `p8-3` 네임스페이스 안에서만 동작합니다.
- 접속 파일과 Token은 저장소·메신저에 올리지 않습니다.

```bash
export KUBECONFIG=<받은 접속 파일 경로>
kubectl -n p8-3 get pods
```

### 배포 확인

GitHub Actions의 `Deploy` 실행에서 마지막 단계(배포 뒤 상태 보기)의 출력을 봅니다. 직접 확인할 때는 다음과 같습니다.

```bash
kubectl -n p8-3 rollout status deployment/backend
kubectl -n p8-3 get pods -l app=backend       # 2개 모두 2/2 Running
curl -s https://p8-3.skala-ai.com/health      # "database":"ok"
```

배포된 서버의 Swagger는 Ingress에 연결되어 있지 않아 port-forward로 엽니다. `APP_ENV`가 `prod`이면 `/docs`가 꺼집니다. 여기서 부르는 API는 배포 DB를 실제로 바꿉니다.

```bash
kubectl -n p8-3 port-forward svc/backend 8080:80    # http://localhost:8080/docs
```

### 되돌리기

```bash
kubectl -n p8-3 rollout undo deployment/backend
kubectl -n p8-3 rollout status deployment/backend --timeout=300s
```

- 직전 Pod 정의(이미지·실행 명령)로 돌아갑니다. ConfigMap과 DB 스키마는 되돌아가지 않습니다.
- 그다음 원인이 된 커밋을 `develop`에서 되돌리고 다시 릴리스합니다. 그대로 두면 다음 배포가 같은 변경을 다시 적용합니다.

### 로그와 모니터링

```bash
kubectl -n p8-3 logs deploy/backend -c backend --tail=100
```

- `backend` 컨테이너는 로그를 화면(`kubectl logs`)과 `/logs/app.log` 양쪽에 씁니다. `logship`(fluent-bit)이 그 파일을 읽어 같은 네임스페이스의 Loki(`loki:3100`)로 보냅니다. 설정은 `k8s/backend.yaml`의 ConfigMap `logship-config`입니다.
- Loki·Prometheus·Grafana는 같은 네임스페이스에 따로 올려 두었고, 그 매니페스트는 이 저장소에 없습니다. Grafana는 별도 Ingress `grafana`가 여는 `https://p8-3.skala-ai.com/grafana`에서 봅니다.
- Grafana에서 `{job="backend"}`로 로그를 검색합니다. 5xx 응답이나 ERROR 로그가 생기면 Slack으로 알림이 갑니다.
- `Dockerfile`의 `CMD`를 바꾸면 `k8s/backend.yaml`의 `command`도 같이 바꿉니다. 배포 환경은 `command`가 `CMD`를 대신합니다.

### RDS 접속

RDS는 클러스터 안에서만 접속됩니다. [RDS 만들기](#rds-만들기)의 `psql` 명령을 로컬에서 실행하려면 클러스터 안에 중계 Pod를 띄우고 port-forward로 연결합니다.

```bash
# 1. 중계 Pod
kubectl -n p8-3 run pg-tunnel --image=alpine/socat --restart=Never -- \
  tcp-listen:5432,fork,reuseaddr tcp-connect:<endpoint>:5432
# 2. 로컬 15432 → 중계 Pod (이 터미널은 열어 둔다)
kubectl -n p8-3 port-forward pod/pg-tunnel 15432:5432
```

다른 터미널에서 접속 값을 넣고 작업합니다. [RDS 만들기](#rds-만들기)의 첫 줄(`export PGHOST=<endpoint> …`)은 건너뛰고 아래 줄을 대신 씁니다. 비밀번호는 `psql`이 물을 때 입력합니다.

```bash
# 3. 접속 값 (중계 Pod를 거치므로 호스트는 localhost)
export PGHOST=localhost PGPORT=15432 PGDATABASE=<db> PGUSER=<user> PGSSLMODE=require
# 4. 여기서 psql 작업을 한다
psql -X -c 'select 1'
# 5. 끝나면 중계 Pod를 지운다 (터미널을 닫아도 Pod는 남는다)
kubectl -n p8-3 delete pod pg-tunnel
```

### 비밀값

비밀값은 저장소·이미지·ConfigMap에 넣지 않고 K8s Secret에만 둡니다.

| Secret | 키 | 만드는 곳 |
|---|---|---|
| `rds-credentials` | `PGPASSWORD` | 클러스터 운영 측에서 제공 |
| `app-secrets` | `OPENAI_API_KEY`, `QDRANT_URL`, `QDRANT_API_KEY`, `LANGSMITH_API_KEY`, `SESSION_SECRET` | 팀이 한 번 만듭니다 |

```bash
# 위 키 5개를 KEY=값 형식으로 적은 파일에서 만든다. 파일은 만든 뒤 지우고, 저장소에 올리지 않는다.
kubectl -n p8-3 create secret generic app-secrets --from-env-file=<파일>
```

- 배포 환경은 `app-secrets`에 키 5개가 모두 있어야 Pod가 뜹니다 (LangSmith 키 포함).
- 파일에는 값을 따옴표 없이 적습니다. `--from-env-file`은 따옴표를 값의 일부로 읽습니다.
- 이미 있는 Secret을 바꿀 때는 아래처럼 덮어쓰고, Pod를 다시 띄워야 새 값을 읽습니다.

```bash
kubectl -n p8-3 create secret generic app-secrets --from-env-file=<파일> --dry-run=client -o yaml | kubectl apply -f -
kubectl -n p8-3 rollout restart deployment/backend
```

### 다른 환경으로 옮길 때 바꿀 곳

| 파일 | 바꿀 값 |
|---|---|
| `.github/workflows/deploy.yml` | IAM 역할(`role-to-assume`), 리전, 클러스터 이름, ECR 경로, 네임스페이스, 노드 CPU 종류(`PLATFORM`) |
| `k8s/backend.yaml` | 네임스페이스, ConfigMap의 `POSTGRES_*`·`APP_ENV`·`LANGSMITH_PROJECT`, `logship-config`의 Loki 주소, 자원 요청·상한 |
| FE 저장소 `k8s/ingress.yaml` | 도메인, 접속을 허용할 IP 대역, `ingressClassName`, TLS Secret 이름 |

## 외부 서비스

서버가 쓰는 외부 서비스입니다. 키는 로컬에서는 `.env`, 배포 환경에서는 Secret `app-secrets`에 넣습니다. 저장소에는 키가 없습니다.

| 서비스 | 용도 | 과금 | 사이트 | 설정 키 |
|---|---|---|---|---|
| OpenAI API | Agent의 LLM (RCA·CAPA·물어보기) | 유료 (토큰 사용량) | <https://platform.openai.com> | `OPENAI_API_KEY` |
| Qdrant Cloud | KGMP·SOP·논문 벡터 검색 (읽기 전용 키) | 요금제에 따라 다름 | <https://cloud.qdrant.io> | `QDRANT_URL`, `QDRANT_API_KEY` |
| LangSmith (선택) | Agent 실행 추적 | 요금제에 따라 다름 | <https://smith.langchain.com> | `LANGSMITH_API_KEY` |
| Hugging Face Hub | 임베딩 모델(`intfloat/multilingual-e5-small`)을 이미지 빌드 때 내려받음 | 무료, 키 없음 | <https://huggingface.co/intfloat/multilingual-e5-small> | 없음 |
| AWS (EKS·ECR·RDS) | 배포 환경 | 유료 | <https://aws.amazon.com> | 없음 (OIDC) |
| Jira | 이슈 연동 (개발 절차용, 서버 동작과 무관) | 요금제에 따라 다름 | <https://www.atlassian.com/software/jira> | 저장소 Secret `JIRA_USER_EMAIL`, `JIRA_API_TOKEN` |

모델별 추정 단가는 `.env.example`의 `MODEL_PRICING`에 있습니다.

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
