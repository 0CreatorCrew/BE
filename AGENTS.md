# AGENTS.md — CreatorCrew BE

이 레포에서 작업하는 AI 코딩 에이전트를 위한 규칙 문서.
[zhanymkanov/fastapi-best-practices](https://github.com/zhanymkanov/fastapi-best-practices/blob/master/AGENTS.md)를
이 프로젝트의 Python 버전·폴더 구조(Layered Architecture)에 맞게 수정했다.
사람용 실행 가이드는 [README.md](./README.md) 참고.

## 프로젝트 개요 & 명령어

- FastAPI 기반 API 서버, **Layered Architecture** (`app/` 아래 레이어별 패키지)
- **LangGraph 에이전트 서비스** 골격 포함 ([agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit) 구조 차용). 등록된 에이전트: `rca`(근본원인 분석, 백그라운드 전용), `capa`(시정·예방조치·유효성 평가, 백그라운드 전용), `chat`(물어보기, `/chat/threads` 대화 + 질문별 SSE, 세션은 checkpointer)
- **보고서 관리**: 배치별 발생 → RCA → CAPA → 유효성 평가 → 완료보고서 상세·편집·승인 (아래 "Reports")
- Python **3.12** 고정, 환경/의존성 관리는 **uv만** 사용
- DB: PostgreSQL — 로컬은 Docker `postgres:18`(`compose.yaml`), 배포는 AWS RDS. 스키마 정본은 `data/schema.sql`

```shell
uv sync                                  # 의존성 설치 (.venv 생성)
uv run uvicorn app.main:app --reload     # 개발 서버 (http://localhost:8000)
docker compose up -d                     # 로컬 PostgreSQL 18 (첫 기동 시 data/schema.sql 적용)
docker compose run --rm seed             # 시연 데이터 적재 (data/dump.sql). 851·852는 예정 배치, 기록은 시연 API로
uv run pytest                            # 테스트 (Docker가 켜져 있으면 DB 통합 테스트 포함)
uv run ruff check --fix .                # 린트
uv run ruff format .                     # 포맷
uv add <pkg> / uv add --dev <pkg>        # 의존성 추가
```

### 규칙
- `pip install`, `requirements.txt`, `python -m venv` 사용 금지. 의존성은 반드시 `uv add`로 추가하고
  `pyproject.toml`과 `uv.lock`을 **함께** 커밋한다.
- `.env`는 커밋 금지. 새 환경변수를 추가하면 `app/core/config.py`의 `Settings`와 `.env.example`을 **같이** 수정한다.
- 비밀값(비밀번호, 키, 토큰)을 코드에 하드코딩하지 않는다.

## Compatibility Matrix

`uv.lock` 기준 현재 버전. 예제 코드는 이 버전을 전제로 한다.

| Dependency        | Version            | Notes                                                       |
|-------------------|--------------------|-------------------------------------------------------------|
| Python            | 3.12 (`>=3.12,<3.13`) | `.python-version`으로 고정. `StrEnum`, `X \| Y`, `type` 별칭 사용 가능 |
| FastAPI           | 0.165              | `Annotated[T, Depends(...)]`가 표준 형태                     |
| Pydantic          | 2.14               | v1 API(`json_encoders`, `.dict()`, `class Config`) 사용 금지 |
| pydantic-settings | 2.16               | `BaseSettings`는 이 패키지에서 import                        |
| Starlette         | 1.10               | FastAPI 의존성                                              |
| uvicorn           | 0.55 (`[standard]`)| ASGI 서버                                                   |
| httpx             | 0.29 (dev)         | 테스트에서 `ASGITransport`로 in-process 호출                 |
| pytest            | 9.2 (dev)          | async 테스트는 `@pytest.mark.anyio` (pytest-asyncio 미사용)  |
| ruff              | 0.17 (dev)         | black/isort/flake8 대체                                     |
| langgraph         | 1.2                | 에이전트 그래프. checkpointer/store로 대화 메모리             |
| langchain-core    | 1.8                | 메시지 타입(`HumanMessage`, `AIMessage` …), `RunnableConfig` |
| langchain-openai  | 1.8                | `ChatOpenAI` — 직접 생성 금지, `get_model(ModelSpec)` 사용 (`reasoning_effort`·`max_retries`) |
| PostgreSQL        | 18 (로컬 Docker) / RDS | 스키마 정본 `data/schema.sql`                               |
| SQLAlchemy        | 2.1 (`[asyncio]`)  | async API(`AsyncSession`, `async_sessionmaker`), 2.0 스타일 `select()` |
| psycopg           | 3.3 (`[binary]`)   | 유일한 PostgreSQL 드라이버 (`postgresql+psycopg`). `asyncpg` 금지 |
| testcontainers    | 4.15 (dev)         | DB 통합 테스트용 `postgres:18` 컨테이너                      |
| qdrant-client     | 1.20               | `AsyncQdrantClient` — lifespan에서 워커당 1개 (`app/db/vector.py`) |
| onnxruntime       | 1.32 (CPU)         | 쿼리 임베딩. `multilingual-e5-small` FP32 ONNX. torch·`onnxruntime-gpu` 미사용 |
| tokenizers        | 0.23               | HF `tokenizer.json` 로드 (e5 토크나이저)                      |
| huggingface-hub   | 2.5                | 임베딩 모델 다운로드(`hf_hub_download`) → HF 캐시             |
| scipy             | 1.18               | 통계 검정 (`spearmanr`, `mannwhitneyu`) — `app/core/stats`   |
| scikit-learn      | 1.9                | RandomForest (변수 중요도) — `app/core/stats/importance.py`  |
| shap              | 0.54               | `TreeExplainer`. numba 의존성 없음 (pandas는 따라옴). 함수 안에서 지연 import |
| langgraph-checkpoint-postgres | 3.2        | 에이전트 메모리(`AGENT_MEMORY_BACKEND=postgres`). 테이블은 `agent_memory` 스키마 |
| psycopg-pool      | 3.3 (`psycopg[pool]`) | checkpointer·store 공용 `AsyncConnectionPool` (`app/agents/memory.py`) |
| Alembic           | **도입 예정**       | async 템플릿                                                |
| PyJWT             | **도입 예정**       | `python-jose` 사용 금지(유지보수 중단)                       |

## Project Structure

**레이어별로 패키지를 나눈다** (도메인별 `src/{domain}/` 구조가 아님).

```
app/
├── main.py              # create_app() 팩토리, lifespan, 라우터 등록, CORS
├── core/
│   ├── config.py        # Settings(BaseSettings) + get_settings()
│   ├── exceptions.py    # 도메인 예외 (AppError 하위). 메시지 = 오류 응답 detail (한국어)
│   ├── timezone.py      # KST, to_kst()·to_naive_kst()
│   ├── logging_config.py # 로깅 설정, log context(bind_log_context), text/json 포맷터
│   ├── tracing.py       # LangSmith Client 홀더(tracing) — 실행마다 LangChainTracer 생성
│   ├── llm_models.py    # LLM 모델 이름 enum, 작업 ModelTask·등급 ModelTier·TASK_TIERS, ModelSpec, ModelPrice
│   ├── llm.py           # get_model(ModelSpec | 모델 이름) — LangChain chat model 팩토리 (프로필별 캐시)
│   ├── embeddings.py    # get_embedder() — 쿼리 임베딩 (onnxruntime CPU, e5 접두사)
│   ├── batch_variables.py # 배치 비교 변수 카탈로그 (열 이름 → 화면 이름·단위·6M·출처, 다르게 부르는 이름 VARIABLE_ALIASES)
│   └── stats/           # 공용 통계 분석 (순수 계산, I/O 없음) — 아래 "Statistics" 참고
│       ├── table.py     # FeatureTable → numpy, 변수 존재 검사
│       ├── outliers.py  # 변수별 Z-score · IQR
│       ├── hypothesis.py # Spearman · Mann-Whitney U + Holm 보정
│       ├── importance.py # RandomForest + SHAP
│       └── runner.py    # async 진입점 (스레드 오프로드 + 동시 실행 제한 + 로그)
├── api/                 # [Presentation] HTTP 라우터
│   ├── deps.py          # Annotated Depends 모음 (SettingsDep, ServiceDep, AgentRegistryDep 등)
│   ├── errors.py        # 도메인 예외 → HTTP status 매핑
│   ├── middleware.py    # RequestLoggingMiddleware (순수 ASGI, X-Request-ID, access 로그)
│   ├── sse.py           # SSE 직렬화·헤더·StreamingResponse — api 레이어 공용 (아래 "SSE")
│   ├── report_docs.py   # 보고서 라우트 공용 Swagger 오류 응답 (responses(READ|WRITE))
│   ├── health.py        # GET /health (버전 prefix 없음)
│   └── v1/
│       ├── router.py    # api_router — 도메인 라우터를 여기서 include (prefix /api/v1)
│       ├── rca.py       # RCA 시작(202)·진행·결과·근거 자료, RCA 보고서 편집·발송·승인 (/rca/{id}/report)
│       ├── incidents.py # 보고서 목록·목록 변경 SSE·처리 대기 카드·라이프사이클, 발생보고서 상세·편집·승인(→ RCA 자동 시작)
│       ├── batches.py   # 수율 대시보드 배치 카드: 공정 진행 상태·수율·양품 수·같은 주성분 로트 평균
│       ├── campaigns.py # 수율 대시보드 상단 그래프(운영 중인 캠페인), 과거 이력 조회(타정 완료 배치 + 같은 캠페인의 예정 배치, 3m·6m·1y·all·날짜 범위)
│       ├── capa.py      # CAPA 보고서 편집·승인, 조치 이행 기록, 유효성 평가 (/capa/{id}…)
│       ├── completion.py # 완료보고서 편집·작성 완료(사건 종결)
│       ├── chat.py      # 물어보기 대화 만들기·다시 열기, 질문 POST /chat/threads/{id}/messages (SSE)
│       ├── demo.py      # 라이브 시연: 배치 851·852 적재·삭제, CAPA 조치 수행(사건 단위) (local·dev에서만 등록)
│       ├── notifications.py # 알림: 감지 결과 → 수신자별 알림, 목록·미읽음 배지·읽음, 실시간 SSE
│       └── {domain}.py  # 도메인 라우터
├── services/            # [Business] 도메인 로직
│   ├── agent_service.py # 에이전트 실행(invoke/stream, run_state, prepare_state/stream_state) 오케스트레이션
│   ├── investigation_context_service.py # 발생보고서·배치 번호 → InvestigationContext (RCA·CAPA·Chat 입력)
│   ├── chat_service.py  # 물어보기: 대화(소유·제목), 세션 읽기·컨텍스트·사건·내 처리 대기 적재(prepare) → 턴 태스크(ChatTurnRegistry) → 이벤트 스트림
│   ├── rca_service.py   # RCA 백그라운드 실행(rca_runs)·진행 접기·결과 저장/재구성
│   ├── capa_agent_service.py # CAPA Agent 자동 흐름(capa_runs)·확정(capa_plan)·유효성 평가 초안, 놓친 사건 감시
│   ├── background.py    # RCA·CAPA 공용: RunManager·실행 기록(steps) 저장·진행 구독
│   ├── notification_service.py # 알림 공통 모듈: 수율 감지 결과·Agent 완료·품질 담당자 승인 → 수신자별 알림(중복 무시), 목록·읽음, DB 폴링 구독
│   ├── report_workflow.py # 보고서 상태 전이·역할·담당자 규칙, 문서 상태 문구 (순수 모듈, I/O 없음)
│   ├── report_access.py # lock_for — 잠금 → 404 → 403 → 409(상태) 공용 진입점
│   ├── incident_service.py # 보고서 목록·카드·라이프사이클 (요청 단위 세션)
│   ├── incident_watch_service.py # 보고서 목록 변경 구독 (DB 폴링, 목록 행 비교)
│   ├── incident_report_service.py # 발생보고서 상세·편집·승인 → 커밋 뒤 RcaService.start
│   ├── rca_report_service.py # RCA 보고서 편집(편집 기록)·품질 담당자 발송·승인(알림)
│   ├── demo_service.py  # 라이브 시연: CSV → 배치 기록, 일탈 판정·초안·알림(한 트랜잭션), CAPA 조치 수행, 파생 데이터 전체 삭제
│   ├── demo_source.py   # 시연 CSV 해석 (순수 계산)
│   ├── incident_draft.py # 발생보고서 초안 문장 (순수 함수)
│   ├── batch_service.py # 배치 카드: 공정 상태·지금 볼 공정·양품 수(순수 함수), 로트 평균 비교
│   ├── campaign_service.py # 운영 중인 캠페인 묶기·집계, 배치 상태 판정(batch_state)
│   ├── capa_service.py  # CAPA 편집·승인(조치 시작), 유효성 평가 뒤 CAPA 보고서 승인, 조치 이행 기록
│   ├── effectiveness_service.py # 유효성 평가 조회·임시 저장·승인(→ 완료보고서 초안)
│   ├── completion_service.py # 완료보고서 편집·작성 완료(사건 종결)
│   └── {domain}_service.py
├── agents/              # [Agent] LangGraph 그래프와 실행 인프라
│   ├── registry.py      # AgentRegistry + agent_registry (에이전트 등록 위치)
│   ├── callbacks.py     # AgentRunLogger — 실행 1건의 LLM 호출·토큰·툴 호출 집계 (내용 X), 모델별 토큰·추정 비용·작업별 지표
│   ├── model_routing.py # task_model()·task_config() — 작업별 모델 선택 + `task:` tag (LLM을 부르는 노드 공용)
│   ├── lazy.py          # LazyLoadingAgent (async 초기화가 필요한 에이전트용)
│   ├── memory.py        # checkpointer / store 생성 (memory | postgres — 풀 1개, `agent_memory` 스키마)
│   ├── messages.py      # LangChain 메시지 ↔ ChatMessage 변환, 툴 루프 정리(answered_messages·tool_call_log)
│   ├── progress.py      # emit_step()·emit_answer()·SKIP_STREAM_TAG — 진행·답변 custom 스트림 이벤트
│   ├── tools/           # RCA·CAPA·Chat 공용 툴 — 아래 "Agent Tools" 참고
│   │   ├── _tooling.py      # 공통: state 값 → InvestigationContext, 입력 오류 → ToolException("[code] …"), JSON
│   │   ├── analysis.py      # 통계 툴 계산층 (InvestigationContext, 인자) -> dict. state 무관
│   │   ├── stats_tools.py   # build_stats_tools(context_key) — InjectedState 래퍼 6개
│   │   ├── lookup.py        # 조회·계산 툴 계산층 (배치 값·기록·같은 로트/설비 배치·배치 비교·집계)
│   │   ├── context_tools.py # build_context_tools(context_key) — 조회·계산 툴 6개
│   │   ├── case_tools.py    # 사건 툴 (Chat): get_past_cases — 지난 사건, get_incident_status — 사건 진행, find_similar_cases — 원인이 비슷한 사건, get_my_tasks — 질문자의 처리 대기
│   │   └── document_tools.py # search_regulation — KGMP 고시 검색, search_literature — 원인 논문 검색 (RCA 5 Why), search_sop — 사내 SOP 검색 (CAPA·Chat)
│   ├── rca/             # RCA Agent — 아래 "RCA Agent" 참고
│   ├── capa/            # CAPA Agent — 아래 "CAPA Agent" 참고 (graph·state·nodes·write·verify·evaluation·prompts)
│   │   ├── graph.py         # build_rca_graph(model_factory) / rca_graph
│   │   ├── state.py         # RcaState (CONTEXT_KEY="rca_context"), FiveWhyTask
│   │   ├── nodes.py         # 단계 노드 (gather·hypothesize·five_why·relate·consolidate·prioritize·draft)
│   │   ├── five_why.py      # 가설 하나의 5 Why 서브그래프 + 근거 검증(verify_chain)
│   │   ├── screening.py     # 1단계 결정적 분석(평소 값 비교·RF 학습 ModelFit), 유사 사례, 인자 차트 series
│   │   ├── progress_text.py # 진행 화면 '한 일' 문구 (완료 이벤트, 순수 함수, 70자)
│   │   ├── scoring.py       # 근거 점수·판정 가드·우선순위 (순수 함수)
│   │   └── prompts.py       # 프롬프트 + 6M별 툴 playbook
│   ├── chat/            # Chat Agent (물어보기) — 아래 "Chat Agent" 참고
│   │   ├── graph.py         # build_chat_graph(model_factory) / chat_graph
│   │   ├── state.py         # ChatState — 세션(messages·summary·session) / 턴 입력·임시 / 출력 (CONTEXT_KEY, CONTEXTS_KEY)
│   │   ├── targets.py       # resolve_targets — 질문 + 이전 맥락 → 대상 확정, 바로 답할 경우 (순수 함수)
│   │   ├── nodes.py         # understand·resolve·answer_directly·agent·respond·finalize, 툴 결과 → 출처·issue·비교
│   │   └── prompts.py       # 프롬프트 (질문 이해, 툴 루프, 답변)
│   └── {agent_name}.py  # 에이전트 그래프
├── repositories/        # [Data Access] DB 쿼리. AsyncSession은 여기서만
│   ├── product_repository.py  # 샘플 도메인
│   ├── vector_search_repository.py  # Qdrant 검색 (범용 search + search_kgmp·search_reason·search_sop). 에이전트 Tool 공용
│   ├── batch_analysis_repository.py # 배치 비교 분석 행 (focus 배치, 같은 제품·공정 배치, 원료 시험, IPC)
│   ├── rca_repository.py # rca_agent_run·rca_report·가설·5 Why·근본원인·조사 데이터
│   ├── capa_agent_repository.py # capa_agent_run·검토 이력(capa_action_revision)·확정·capa_eval_batch, 놓친 사건 조회
│   ├── notification_repository.py # notification (중복 무시 insert, 수신자별 목록·새 알림·미읽음, 읽음 최초 1번)
│   ├── chat_thread_repository.py # 물어보기 대화 목록 chat_thread (소유자·제목·최근 질문 일시)
│   ├── incident_repository.py # 보고서 목록(담당 범위·필터·검색·정렬)·상태별 건수, 발생보고서 잠금·갱신(updated_at)
│   ├── batch_repository.py # 배치·공정 단계(mo_step + br_step)·사건, 같은 주성분 로트를 쓴 배치
│   ├── demo_repository.py # 시연 배치 insert, FK를 따라 제조지시에 딸린 행 전부 delete
│   ├── campaign_repository.py # 캠페인 × 배치 × 타정 수율·상하한·사건 (배치마다 한 행)
│   ├── capa_repository.py # capa_plan·capa_action·평가 배치·유효성 평가(capa_effectiveness_review)
│   ├── completion_repository.py # completion_report (초안·갱신)
│   └── {domain}_repository.py
├── models/              # SQLAlchemy ORM 모델 46개 (data/schema.sql을 따른다)
│   ├── master.py        # product, material, equipment, process, process_param, people, campaign
│   ├── product_standard.py / manufacturing_order.py / batch_record.py / quality.py / incident.py / notification.py / chat.py
│   └── __init__.py      # 전체 import → Base.metadata 등록
├── schemas/             # Pydantic 요청/응답 DTO
│   ├── base.py          # 공용 CustomModel (시각을 KST `+09:00`으로 직렬화)
│   ├── error.py         # 오류 응답 본문 ErrorResponse (모든 API 공용)
│   ├── vector_search.py # KgmpChunk, KgmpSearchHit, KgmpKind
│   ├── stats.py         # FeatureTable, *Params, *Report (통계 분석 입력·옵션·결과)
│   ├── investigation.py # InvestigationContext, VariableInfo, FocusBatch, BatchFacts, EvidenceRef, AgentStep
│   ├── rca_agent.py     # RCA 그래프 내부 모델 (LLM 구조화 출력 *Draft, 검증된 FiveWhyChain, RcaResult)
│   ├── rca.py           # RCA API DTO (진행·결과·근거 자료)
│   ├── capa_agent.py    # CAPA 그래프 내부 모델 (LLM 구조화 출력 *Draft, FlowPause·ReviewAnswer, EvalFacts)
│   ├── capa_review.py   # CAPA Agent 요청·응답 DTO (CapaRun·CapaRunAccepted, 검토 이력, 확정)
│   ├── chat.py          # 물어보기 DTO (ChatSessionMemory·ChatFocus·InterestBatch, ChatResult, ChatIssue, 대화 ChatThread*, SSE ChatStreamEvent)
│   ├── chat_agent.py    # Chat 그래프 내부 모델 (LLM 구조화 출력 ChatPlan, 확정 대상 ChatTargets)
│   ├── notification.py  # 알림 DTO (YieldEventRequest, NotificationItem·YieldDetail·NotificationTarget, SSE NotificationStreamEvent)
│   ├── incident.py      # 보고서 목록(화면 상태 DisplayStatus)·변경 이벤트·카드·라이프사이클, 발생보고서, 공용 ReportUpdate(저장 요청)
│   ├── rca_report.py    # RCA 보고서 (ReportField: editable | edited | locked)
│   ├── demo.py          # 시연 배치 적재·삭제·조치 수행 응답
│   ├── batch.py         # 배치 카드 (BatchStep, CurrentStep, LotComparison)
│   ├── campaign.py      # 운영 중인 캠페인 (CampaignBatch, ActiveCampaign)
│   ├── capa.py          # CAPA 보고서(CAPA 분석 화면의 도출 이유·유사 사례·문서 근거 포함)·조치 이행 기록
│   ├── effectiveness.py # 유효성 평가 (수율 차트, 지표 카드, 근거, 평가)
│   ├── completion.py    # 완료보고서
│   └── {domain}.py
└── db/
    ├── base.py          # Base + naming convention
    ├── session.py       # Database 홀더 (engine / 요청 단위 세션 / 짧은 transaction()) + database 싱글톤
    └── vector.py        # VectorDatabase 홀더 (AsyncQdrantClient) + vector_database 싱글톤
data/
├── schema.sql           # PostgreSQL DDL 정본 (ERDCloud ERD261123에서 생성)
├── dump.sql             # 시연 데이터(2026년): 716·717(종결)·718·850(12월 10일 타정) + 과거 배치 24개 + 예정 배치 851~861(제조지시·공정 기준만, 지시일 12월 10일~20일). 캠페인 143(704~715)·144(716~718)·920012(838~849) 종료, 920013(850~861, 12배치) 운영 중. schema.sql 다음에 한 번, compose의 seed 서비스가 실행
└── csv/                 # 시연 타정 원본 (dump.sql과 시연 API가 같이 읽는다)
compose.yaml             # 로컬 postgres:18
tests/
├── conftest.py          # anyio_backend, client, fake_registry(echo 에이전트) fixture
├── test_{domain}.py     # DB 불필요한 테스트
├── test_chat_turns.py  # 물어보기 턴 태스크 — done 뒤 압축·저장, 연결 끊김, 409·대기 (DB 불필요)
│                       # (chat/test_history.py — 지난 사건·사건 진행, chat/test_similar.py — 원인이 비슷한 사건, chat/test_my_tasks.py — 역할·내 처리 대기)
├── test_batch_card.py  # 배치 카드 규칙 — 공정 상태·현재 공정·양품 수·평균 (DB 불필요)
├── test_campaign_state.py # 수율 대시보드 배치 상태 규칙 (DB 불필요)
├── test_incident_draft.py # 발생보고서 초안 문장 (DB 불필요)
├── test_demo_source.py  # 시연 trace 일시 이동 — 타정 종료 = 적재 시각, 간격·값·IPC 상세, 비교시험 (DB 불필요)
├── test_errors.py       # 오류 응답 본문 (DB 불필요)
├── test_model_metrics.py # 모델 조합 비교 지표 — 서버 JSON 로그 → metrics.json → 조합 판정 (DB 불필요)
├── test_response_time.py # 응답 시각 +09:00, CustomModel 누락 검사 (DB 불필요)
├── test_notification_text.py # 알림 제목·요약·부족분(%p), SSE id 줄 (DB 불필요)
├── test_report_workflow.py # 보고서 상태 전이·권한·문서 상태 문구 (DB 불필요)
├── test_rca_progress.py # RCA 진행 스냅샷 — 지금 하는 일·5 Why 수·6M 칸, 종료 문구, 이전 기록 (DB 불필요)
├── test_capa_similar.py / test_capa_document_evidence.py # CAPA 분석 유사 사례 순위·문서 근거 묶기 (DB 불필요)
├── stats/               # app/core/stats 단위 테스트 (합성 데이터, 외부 의존 없음)
├── agents/              # 공용 툴·progress 테스트 (합성 InvestigationContext, 외부 의존 없음)
│   ├── rca/             # RCA 그래프 — 대본 모델(fake_model.ScriptedModel) + 실제 툴·통계
│   ├── capa/            # CAPA 흐름·쓰기·검증·평가 — 대본 모델(fake_model.ScriptedCapaModel) + InMemorySaver
│   └── chat/            # Chat 그래프 — 대본 모델(fake_model.ScriptedChatModel) + 실제 툴·통계 (세션·압축 포함)
├── vector/              # 실제 Qdrant Cloud + 실제 임베딩 모델 테스트 (QDRANT_* 없으면 skip, 읽기 전용)
└── db/                  # testcontainers postgres:18 통합 테스트 (Docker 없으면 skip)
    ├── conftest.py      # postgres_url(세션 스코프), database(get_database override + TRUNCATE)
    ├── test_seed.py     # 시연 데이터(dump.sql) 적재·재실행·오류, 717 종결 보고서, 851 알림 → RCA 승인, 예정 배치 대시보드, 과거 이력 상태(예정 853~861 포함), 850~852 카드
    ├── test_demo.py     # 시연 API — dump.sql과 값 대조, CSV 값 보존, 적재 시각(851·852 겹침), 적재·삭제 반복, 조치 수행 → 852 적재 → 평가, 종결까지 전체 시연, 실행 중 RCA 삭제
    ├── test_schema.py   # schema.sql ↔ ORM 일치 검사
    ├── test_rca.py      # RCA API — 대본 RCA 그래프로 시작·진행·저장·다시 분석
    ├── test_capa.py / test_capa_api.py # CAPA Agent — 자동 흐름·확정·유효성 평가·놓친 사건·POST /capa/{id}
    ├── test_agent_memory.py # Postgres checkpointer — 새 풀에서도 이어지는 thread, agent_memory 스키마
    ├── test_batches.py  # 배치 카드 API — 공정 상태·보류·양품 수, 로트 평균 대상·결측, 401·404
    ├── test_campaigns.py # 운영 중인 캠페인 API — 종료·다른 제품 제외, 배치 전부·순서·상태 / 과거 이력 — 완료 배치(운영 중·종료) + 같은 캠페인의 예정 배치(진행 중은 제외), 걸친 캠페인은 전부, 최근 완료일 기준 기간, 날짜 범위, 422
    ├── test_notifications.py # 알림 API — 부족분·ID 일치, 이상 추세+일탈 2건·재감지 무시, 읽음 1번, 수신자 분리·재연결
    ├── test_chat.py     # 물어보기 API — 대화 소유·409·제목, SSE 순서·종료, seed 값 비교, 후속 질문, 재시작 뒤 맥락
    ├── test_chat_seed.py # 물어보기 × dump.sql — '저번에…'가 717(851이 종결될 때까지), 851과 비슷한 사건이 717, 사건 진행 상황, 역할별 처리 대기
    ├── report_seed.py   # 보고서 테스트 공용 시드 (담당 엔지니어·QA, RCA·CAPA·평가 배치)
    ├── test_incident_events.py # 목록 변경 SSE — 상태·생성·삭제·RCA 실패·CAPA 초안, 남의 사건, 재연결
    ├── test_incidents.py / test_incident_report.py / test_rca_report.py # 목록·발생보고서·RCA 보고서
    ├── test_capa_report.py / test_effectiveness.py # CAPA·조치 이행 기록·유효성 평가
    └── test_completion.py # 완료보고서 + 발생 승인부터 종결까지 전체 흐름(test_full_lifecycle)
```

### 레이어 의존 규칙

```
api  ──▶  services  ──┬──▶  repositories  ──▶  db / models
                      └──▶  agents  ──▶  core/llm
                              └─(tool)──▶  repositories/vector_search_repository (읽기 전용 검색만)
                              └─(tool)──▶  core/stats  (데이터는 서비스가 만든 state의 InvestigationContext)
 └──────────┴── schemas (api·services·agents 공용 DTO)

services · agents  ──▶  core/stats  ──▶  schemas/stats   (순수 계산, 어느 레이어에서나 호출 가능)
```

- `api`는 `services`만 호출한다. 라우터에서 repository·DB 세션·ORM 모델을 직접 다루지 않는다.
- `services`는 `repositories`를 통해서만 데이터에 접근한다. `fastapi`(`Request`, `HTTPException` 등)를 import하지 않는다.
- `repositories`만 `AsyncSession`을 사용한다. 비즈니스 판단을 넣지 않는다. `commit()`도 하지 않는다 (트랜잭션은 요청 단위).
- `app/api/deps.py`는 조립 지점(composition root)이다. 세션 → repository → service를 여기서만 엮는다.
- `agents`는 `services`에서만 호출한다. api는 `agents`를 import하지 않는다 (`AgentRegistry` 주입은 `app/api/deps.py`에서만).
- 에이전트 Tool은 `vector_search_repository.get_vector_search_repository(settings)`로 검색한다 (HTTP 밖이라 deps.py 대신).
  agents가 다른 repository나 DB 세션을 직접 쓰지는 않는다.
- 역방향 import 금지 (예: services → api, repositories → services).
- 라우터는 Pydantic 스키마를 반환한다. ORM 객체를 그대로 응답으로 노출하지 않는다.

### 새 도메인 추가 체크리스트 (예: `post`)
1. `app/schemas/post.py` — `PostCreate`, `PostResponse` (`from_attributes=True`) …
2. 테이블이 새로 필요하면 `data/schema.sql` → `app/models/` 순서로 추가 (아래 "스키마 변경 절차")
3. `app/repositories/post_repository.py` — 쿼리 (`app/repositories/product_repository.py` 참고)
4. `app/services/post_service.py` — 비즈니스 로직
5. `app/api/deps.py` — `PostServiceDep` 등 의존성
6. `app/api/v1/post.py` — `router = APIRouter(prefix="/posts", tags=["posts"])`
7. `app/api/v1/router.py` — `api_router.include_router(post.router)`
8. `tests/db/test_post.py` — 실제 DB로 테스트 (`database` fixture)

### Import 규칙
절대 경로(`app.`)만 사용. 다른 모듈의 것을 가져올 때는 모듈 이름을 드러낸다. `import *` 금지.

```python
from app.services import post_service
from app.schemas.post import PostCreate, PostResponse
from app.core.config import get_settings
```

## Agents — LangGraph

[agent-service-toolkit](https://github.com/JoshuaC215/agent-service-toolkit)의 골격을 레이어 구조로 옮긴 것.

### 요청 흐름
```
POST /api/v1/agents/{agent_id}/invoke | /stream
  → api/v1/agents.py            (SSE 포맷팅만)
  → services/agent_service.py   (_prepare: 에이전트 조회, agent_config 검증, RunnableConfig 구성,
                                 interrupt 상태면 Command(resume=...))
  → agents/registry.py          (agent_id → 컴파일된 그래프)
  → graph.ainvoke / astream(stream_mode=["updates", "messages", "custom"])
```
- `RunnableConfig.configurable`에 `thread_id`, `user_id`, `model`(기본 모델), `models`(작업 → 모델 프로필 표)가 들어간다
  (`agent_config`에서 이 키는 예약어 → 422).
- 그래프 안에서 모델은 `task_model(factory, config, ModelTask.X)`로 얻고 `ainvoke(..., task_config(config, ModelTask.X))`로
  부른다 (`app/agents/model_routing.py`, 아래 "LLM"). 작업이 없는 간단한 그래프는 `get_model(config["configurable"]["model"])`.
- SSE: `data: {"type": "message"|"token"|"error", "content": ...}` 줄들, 마지막은 `data: [DONE]`.
- 에이전트/agent_config 검증은 스트림 시작 **전에** 끝나므로 404/422는 일반 JSON 에러로 응답된다.

### 새 에이전트 추가 체크리스트 (예: `chatbot`)
1. `app/agents/chatbot.py` — `StateGraph(...).compile()` 또는 `@entrypoint` 함수. 모델은 `get_model()`로만 생성.
   async 초기화(MCP 연결 등)가 필요하면 `LazyLoadingAgent`를 상속해 `load()`에서 그래프 생성.
2. `app/agents/registry.py` — `agent_registry.register("chatbot", Agent(description=..., graph_like=chatbot))`
3. `tests/test_chatbot.py` — 그래프 단위 테스트. HTTP 흐름은 `fake_registry` fixture 패턴 참고 (`tests/conftest.py`)
4. 그래프에 `checkpointer`를 직접 넣지 않는다. lifespan이 모든 에이전트에 공용 checkpointer/store를 주입한다.

```python
# app/agents/chatbot.py (예시)
from langchain_core.runnables import RunnableConfig
from langgraph.graph import START, MessagesState, StateGraph

from app.core.llm import get_model


async def call_model(state: MessagesState, config: RunnableConfig) -> dict:
    model = get_model(config["configurable"]["model"])
    return {"messages": [await model.ainvoke(state["messages"])]}


builder = StateGraph(MessagesState)
builder.add_node("model", call_model)
builder.add_edge(START, "model")
chatbot = builder.compile()
```

### LLM — `app/core/llm.py`
- `get_model(model_name)`만 사용한다 (`@cache`로 모델 인스턴스 재사용). `ChatOpenAI(...)`를 직접 만들지 않는다.
- API 키는 `Settings`에서 명시적으로 넘긴다. pydantic-settings는 `.env`를 `os.environ`에 넣지 않으므로
  LangChain의 환경변수 자동 탐색에 기대지 않는다.
- **모델은 서버가 정한다.** 요청 본문에 `model` 칸을 만들지 않고(보내면 무시), `agent_config`의 `model`·`models`는
  예약어라 422다. `tests/test_agents.py::test_no_request_body_accepts_model`이 검사한다.
- 허용 모델은 `settings.available_models` (키가 설정된 프로바이더만). 아니면 `get_model()`이 `ModelNotAvailableError`.

#### 작업별 모델 (이슈 #71) — `app/core/llm_models.py`, `app/agents/model_routing.py`
LLM을 부르는 곳마다 작업(`ModelTask`)이 있고, 작업은 등급(`ModelTier`, `TASK_TIERS`)에 묶인다. 등급별 모델은 설정이 정한다.
업무 난이도·응답 속도·도구 호출 정확도·비용 중 무엇을 우선하는지가 등급이다.

| 등급 | 작업 (`ModelTask` 값) | 우선 |
|---|---|---|
| `light` | `chat.understand`, `chat.compact` | 속도·비용 (TTFT 앞 분류, `done` 뒤 요약) |
| `standard` | `chat.respond`, `rca.consolidate` | 균형 |
| `tool` | `chat.agent`, `rca.five_why.investigate`, `rca.five_why.conclude`, `capa.write.research`, `capa.write.draft` | 도구 호출 정확도 (`verify_chain`·`chunk_id` 인용 검증) |
| `heavy` | `rca.hypothesize`, `rca.prioritize`, `rca.draft` | 품질 (가설·판정·보고서 서술) |

- 설정: `MODEL_{LIGHT,STANDARD,TOOL,HEAVY}`(비우면 `DEFAULT_MODEL`), `MODEL_*_REASONING_EFFORT`,
  `MODEL_TASK_OVERRIDES`(JSON, 작업 하나만 다른 모델 — effort는 그 등급 값), `LLM_MAX_RETRIES`.
  모두 비우면 모든 작업이 `DEFAULT_MODEL` (기존 동작). `Settings.model_routes`가 작업 → `ModelSpec`(모델 + effort) 표다.
- 잘못된 설정(없는 모델·작업 이름·effort, 키가 없는 모델로 라우팅)은 `Settings` 검증에서 **기동 실패**한다.
  실행 중에 조용히 `DEFAULT_MODEL`로 바꾸지 않는다.
- `AgentService._build_run`이 표를 `configurable["models"]`(JSON 값 — checkpoint 메타데이터에 안전)에 넣고,
  LangSmith metadata에 `models`(등급 → `모델/effort`)·`model_overrides`를 남긴다.
- 노드 규칙: `task_model(factory, config, ModelTask.X)` + `ainvoke(..., task_config(config, ModelTask.X[, SKIP_STREAM_TAG]))`.
  `task_config`가 붙인 `task:<작업>` tag로 LangSmith에서 작업별로 거르고, `AgentRunLogger`가 작업별로 집계한다.
  노드 안에 `task`라는 다른 지역 변수(프롬프트 등)가 흔하므로 작업 변수는 `model_task`로 쓴다.
- `get_model(spec)`은 `(모델, effort)` 단위로 캐시한다. 그래프 factory 타입은 `ModelFactory = Callable[[ModelSpec], BaseChatModel]`
  (테스트 대본 모델은 `lambda _spec: model`).
- 새 LLM 호출을 추가하면 `ModelTask`에 값을 넣고 `TASK_TIERS`에 등급을 정한다 (`tests/test_llm.py::test_every_task_has_a_tier`).
  노드가 자기 작업의 모델을 요청하는지는 `tests/agents/routing.RoutingProbe`로 검사한다 (작업마다 다른 프로필 12개).
- 기본 배정은 측정으로 정한다: `scripts/demo_scenario.py --server-log … --label …` → `metrics.json` →
  `scripts/compare_models.py` (README "모델 조합 비교"). 지표 계산은 `scripts/model_metrics.py`(`tests/test_model_metrics.py`).
- 프로바이더 추가: `llm_models.py`에 enum 추가 → `AllModelEnum`에 union → `config.py`에 키·`available_models` 분기 →
  `llm.py`에 생성 분기 → `.env.example`.

### 대화 메모리 — `app/agents/memory.py`
- **checkpointer**: `thread_id` 단위 단기 메모리 (대화 히스토리, interrupt 재개). **store**: thread를 넘나드는 장기 메모리.
- `AGENT_MEMORY_BACKEND=memory`(기본): `InMemorySaver` / `InMemoryStore` — 서버 재시작 시 사라지고 워커끼리 공유되지 않는다.
  테스트·DB 없는 기동용. 물어보기 세션을 유지하려면 로컬·배포 모두 `postgres`를 쓴다.
- `AGENT_MEMORY_BACKEND=postgres`: `open_memory(settings)`가 `POSTGRES_*`와 같은 DB에 `psycopg_pool.AsyncConnectionPool` 1개
  (`autocommit`, `dict_row`, `prepare_threshold=0`, `search_path=agent_memory`)를 열고 `AsyncPostgresSaver`·`AsyncPostgresStore`가
  같이 쓴다. `CREATE SCHEMA IF NOT EXISTS agent_memory` → `setup()`(라이브러리 마이그레이션) 순서. DB 설정이 없으면 기동 실패
  (`DatabaseNotConfiguredError`).
  - 테이블(`checkpoints`, `checkpoint_*`, `store`, `*_migrations`)은 **라이브러리가 관리**한다. `data/schema.sql`·ORM에 넣지 않고,
    도메인 스키마(public)와 섞이지 않게 `agent_memory` 스키마에 둔다 (`test_schema`가 public만 비교).
  - 테스트 DB의 TRUNCATE도 `agent_memory`는 건드리지 않는다 (테스트마다 다른 thread_id).
- 메모리를 붙일 에이전트: `Agent(memory=...)`. 기본은 `chat`(대화형 API) 값을 따른다. 물어보기는 대화형 API에는 숨기고
  메모리는 쓰므로 `Agent(chat=False, memory=True)`. RCA는 둘 다 False.
- 저장된 state 읽기: `AgentService.get_state(agent_id, thread_id)` (메모리 없는 에이전트·없는 thread는 `{}`).

## Vector Search — Qdrant (`app/db/vector.py`, `app/core/embeddings.py`, `app/repositories/vector_search_repository.py`)

- **클라이언트**: `AsyncQdrantClient`는 lifespan에서 워커당 1번 `vector_database.connect()`, 종료 시 `disconnect()`(= `close()`).
  요청/Tool 호출마다 만들지 않는다. `QDRANT_URL`·`QDRANT_API_KEY`가 없으면 vector store 없이 기동하고 검색 시 503.
- **임베딩**: 컬렉션은 `intfloat/multilingual-e5-small`(384, Cosine)로 적재되어 있다. 서빙은 같은 모델의 **FP32 ONNX를 onnxruntime CPU**로
  돌리고 mean pooling + L2 정규화한다 (`tests/vector/test_embeddings.py`가 적재 벡터와 코사인 ≥ 0.999를 검사).
  - e5 규칙: 검색어 `"query: "`, 문서 `"passage: "` 접두사. 접두사는 `Embedder`가 붙이고 repository는 원문만 넘긴다.
  - 적재 문서 텍스트 = `"\n".join(clause_context[*].text + [text])`.
  - 모델은 `get_embedder()`로만 얻는다 (lifespan에서 threadpool로 미리 로드). 첫 기동 시 HF 캐시로 ~470MB 다운로드 →
    배포 이미지는 파일을 미리 받아 `EMBEDDING_MODEL_DIR`로 지정한다.
  - 임베딩은 CPU 작업이므로 async 코드에서는 `anyio.to_thread.run_sync`로 호출한다 (repository가 처리).
- **컬렉션 이름 = alias**: `QDRANT_COLLECTION_KGMP`는 alias(`capa_kgmp`)다. 실제 컬렉션(`capa_kgmp_<해시>`)은 재적재마다
  이름이 바뀌므로 설정에 넣지 않는다. 적재 쪽이 새 컬렉션을 다 올린 뒤 alias를 한 번에 옮긴다 → **서버 수정·재배포 불필요**.
  `tests/vector/test_kgmp_search.py::test_kgmp_collection_is_alias`가 설정값이 alias인지 검사한다.
  ```python
  # 적재 쪽 (쓰기 권한 키). 처음 만들 때는 DeleteAliasOperation을 뺀다.
  client.update_collection_aliases(
      change_aliases_operations=[
          models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name="capa_kgmp")),
          models.CreateAliasOperation(
              create_alias=models.CreateAlias(
                  collection_name="capa_kgmp_<새 해시>", alias_name="capa_kgmp"
              )
          ),
      ]
  )
  ```
- **필터**: 컬렉션이 strict mode라 payload 인덱스가 있는 필드로만 필터할 수 있다 (KGMP는 `kind`, `document_id`). 그 외 필드는 400.
  - 고시 종류는 `search_kgmp(kinds=[KgmpKind.MANUFACTURE | KgmpKind.APPROVAL])`로 좁힌다.
  - `kind` 저장값은 적재 데이터 그대로(`manifacture` / `assign`)다. 코드는 `KgmpKind` 멤버 이름으로만 참조하고,
    값이 바뀌면 enum 값만 고친다. `test_kind_values_match_enum`(facet)이 저장값과 enum의 어긋남을 잡는다.
  - `document_id`는 의미 없는 적재 쪽 ID라 전용 인자를 두지 않는다. 필요하면 범용 `search(query_filter=...)`로 건다.
- **재적재해도 서버를 고쳐야 하는 경우**는 데이터 자체가 바뀔 때뿐이다: `kind` 값 변경(`KgmpKind`),
  임베딩 모델·문서 텍스트 형식 변경(`test_embeddings.py` 실패), 청크 분할 변경(라이브 테스트의 질의/정답 쌍).
- **에러**: 접속 실패·타임아웃·429/5xx → `VectorStoreUnavailableError`(503). 없는 컬렉션(404)·잘못된 필터(400)는 `UnexpectedResponse` 그대로.
- 로그에는 검색어·payload를 남기지 않는다 (`vector search finished`: collection, limit, hits, duration_ms).
- Qdrant 키는 **읽기 전용**이다. 컬렉션 생성·적재·인덱스 추가는 이 서버에서 하지 않는다.
- **원인 논문 컬렉션** `QDRANT_COLLECTION_REASON`(alias `capa_reason`) → `search_reason` → 툴 `search_literature`(RCA 5 Why 전용).
  - 수율 일탈 원인을 다룬 **영어** 논문 3편(습도·수분·부형제 × 타정·정제 물성), KGMP와 같은 e5-small(384, Cosine).
  - payload가 KGMP와 다르다: `kind`에 **논문 제목**, `heading`(=`scope`)에 `제목 · 저자`, `source`(PDF 경로), `clause_context` 없음
    → `ReasonChunk`(`title`←`kind`, `authors`는 `heading`에서). `KgmpKind` 필터는 쓸 수 없다. 인덱스는 `kind`·`document_id`.
  - 점수가 0.9대에 몰려 하한은 `REASON_SEARCH_MIN_SCORE`로 따로 둔다. 영어 질의가 잘 찾힌다(툴 설명에 안내).
  - `tests/vector/test_reason_search.py`가 alias·차원·payload 모양·검색을 확인한다.
- **사내 SOP 컬렉션** `QDRANT_COLLECTION_SOP`(alias `capa_sop`) → `search_sop` → 툴 `search_sop`(CAPA 초안·평가 계획, Chat).
  - "타정 수율 일탈 대응 표준작업절차서" 15청크(한국어), KGMP와 같은 e5-small(384, Cosine). 인덱스는 `source`뿐이라 필터 없이 찾는다.
  - payload: `kind`에 **SOP 제목**, `location`에 절 경로(`3. 작업 절차 > 3.6 …`), `document_id` 없음 → `SopChunk`(`title`←`kind`).
  - 4·5장은 지난 일탈의 **사례**(851·717의 원인·CA·PA)다. `location`에 `사례`가 있으면 `SopChunk.is_case`, 툴 결과 `section: "사례"`
    (아니면 `"절차"`). 이 배치의 사실이 아니므로 CAPA는 참고 사례로만 인용한다.
  - SOP 본문은 '치핑'을 쓰지만 시연 데이터는 '선별 불량'이다 (적재 쪽 문서 그대로, 프롬프트에서 매핑). 하한은 `SOP_SEARCH_MIN_SCORE`.
  - `tests/vector/test_sop_search.py`가 alias·차원·payload 모양(절차·사례 둘 다)·검색을 확인한다.

## Statistics — `app/core/stats/`, `app/schemas/stats.py`

RCA·CAPA 등 여러 기능이 공용으로 쓰는 통계 분석 모듈. DB·HTTP·LLM과 무관한 순수 계산이라 `core`에 둔다
(agents는 services를 import할 수 없으므로 services에 두면 에이전트 툴에서 못 쓴다).

| 분석 | 함수 (동기) | async 진입점 | 용도 |
|---|---|---|---|
| Z-score · IQR | `outliers.score_outliers` | `runner.run_outliers` | focus 배치가 평소 분포에서 벗어났는지 / 전체 이상치 탐색 |
| Spearman + Holm | `hypothesis.spearman` | `runner.run_spearman` | 변수 ↔ 연속 결과(수율 등) 순위상관 |
| Mann-Whitney + Holm | `hypothesis.mann_whitney` | `runner.run_mann_whitney` | 사례 vs 대조 그룹 분포 차이 (이상 배치 vs 정상, 조치 후 vs 전) |
| RF + SHAP | `importance.rf_shap` | `runner.run_rf_shap` | 다변량 변수 중요도 + focus 배치별 기여 변수 |

### 규칙
- 모든 분석은 `(table: FeatureTable, params: *Params) -> *Report`. **데이터(`FeatureTable`)와 옵션(`*Params`)을 분리**한다.
  - `FeatureTable`은 호출하는 쪽이 만든다 (예: 서비스가 repository의 SQL 결과로). stats 모듈은 DB를 모른다.
  - `focus_row_ids`: 비교 대상 행. Z-score·IQR은 focus 행을 **뺀** 나머지로 기준 분포를 만든다(leave-out).
    Mann-Whitney는 `groups`를 생략하면 focus 행 vs 나머지. RF+SHAP은 focus 행마다 기여 변수를 낸다.
- async 코드(서비스, 에이전트 툴)에서는 **`runner.run_*`만** 쓴다. 동기 함수를 이벤트 루프에서 직접 부르지 않는다.
  `runner`가 `anyio.to_thread.run_sync`로 오프로드하고 `CapacityLimiter(2)`로 워커당 동시 분석 수를 제한한다.
  - AGENTS.md의 "CPU-bound >50ms → 워커 프로세스" 규칙의 예외다. 배치 단위 표(1000행 × 30변수)에서
    RF+SHAP이 약 1~2초라 스레드로 충분하다고 판단했다. 수 초를 넘는 입력이 생기면 Arq 등 워커로 분리한다.
- 결측은 변수마다 pairwise 삭제 (RF만 학습 행 중앙값으로 대체). 표본 부족·상수 변수는 예외 없이 `skipped`에 사유와 함께 남긴다.
  분석 자체가 불가능하면(없는 변수, RF 학습 행 < 10, 분류 outcome이 0/1이 아님 등) `StatsInputError` → HTTP 422.
- Holm 보정 family = 한 번 호출에서 실제로 검정한 변수 (skip 제외). `significant`는 `p_adjusted <= alpha`.
- RF는 고정 `random_state`, `n_jobs=1`, 기본 `min_samples_leaf=5`. 잎 수가 SHAP 계산 시간을 좌우한다
  (sklearn 기본값 1이면 1000행에서 SHAP만 ~15초). OOB 점수가 낮으면 `warnings`에 해석 주의를 남긴다.
- 결과에는 `skipped`·`warnings`·표본 수가 항상 들어간다. 해석(보고서·LLM 응답)에 그대로 전달한다.
  상관·중요도는 인과가 아니다 — 원인 판단은 5 Why·기록 확인과 함께 한다.
- 로그는 `runner`가 `stats analysis finished` 1줄 (`method`, `n_rows`, `n_variables`, `skipped`, `duration_ms`).
  **변수명·값·결과는 로그에 남기지 않는다.**
- 반올림·top-k 자르기는 호출하는 쪽(API 응답, 추후 에이전트 툴)에서 한다. stats 모듈은 full precision을 돌려준다.

### 에이전트 툴 — `app/agents/tools/` (아래 "Agent Tools")
- `FeatureTable`은 `InvestigationContext`에 담겨 그래프 state에서 `InjectedState`로 주입된다.
  LLM이 숫자 배열을 툴 인자로 넘기게 하지 않는다 (토큰 낭비·환각).
- 툴 안에서는 `runner.run_*`를 호출하고, `StatsInputError`는 `ToolException`으로 바꿔 LLM이 변수명을 고쳐 재시도하게 한다.

## Agent Tools — RCA·CAPA·Chat 공용 (`app/agents/tools/`, `app/schemas/investigation.py`)

### 데이터 흐름
```
RCA/CAPA 서비스 ─ InvestigationContextService.build_context(incident_id)
Chat 서비스     ─ InvestigationContextService.build_batch_contexts(batch_nos, process_name=...)
                   (BatchAnalysisRepository: focus 배치 + 같은 제품·공정 최근 배치 + 원료 시험 + IPC → FeatureTable)
      └─▶ 그래프 입력 state[context_key] = InvestigationContext   (Chat: 제품·공정별 목록 + 이번 턴 활성 1개)
             └─▶ 툴: InjectedState(context_key)로 읽기만 → analysis.* → core.stats.runner.run_*
```
- 툴은 DB 세션을 열지 않는다. 사건 단위 데이터는 서비스가 실행 전에 만들어 state로 넘긴다.
- `InvestigationContext` = `focus`(배치 카드 값) + `table`(row_ids=배치 번호, focus_row_ids=[조사 배치])
  + `variables`(열 → 화면 이름·단위·6M·출처) + `scope`(비교 범위)
  + `records`(배치 번호 → 숫자가 아닌 기록: 설비, 주성분 로트, 작업 시각, 정지 사유, 이탈 사유).
  변수 카탈로그는 `app/core/batch_variables.py` (원료 시험 `api_*`, IPC `ipc_*`는 DB 항목 마스터에서 자동 생성).
  화면과 다르게 부르는 이름은 `VARIABLE_ALIASES`(예: 분말 수분·투입 수분 → `ipc_powder_container_moisture`)에 둔다. 공백과 끝의
  `상승`·`증가` 같은 말만 빼고 정확히 같을 때만 바꾼다 (`variable_of_alias`) — 주성분 수분(`api_*`)과 섞지 않는다.
  IPC는 6M `측정`이고, 작업실 온도·상대습도·외기 상대습도(`ENVIRONMENT_IPC_ITEMS`)는 `환경`, 용기 개방·대기 시간(`METHOD_IPC_ITEMS`)과
  개방/밀폐 대기 비교시험(`ipc_powder_trial_*`, `TRIAL_IPC_PREFIX` — 일탈 배치에만 있어 평소 값 없음)은 `방법`, 혼합분말 투입 수분(`MATERIAL_IPC_ITEMS`)은 `자재`다 (흡습은 분말 상태라 측정 관리 가설로 세우지 않는다). 외기 온도는 데이터에 없다.
- CAPA 조치 후 배치처럼 기준 범위 밖 배치는 `build_context(..., include_order_ids=[...])`로 넣는다.
- `build_batch_context(batch_nos)`(발생보고서 없이 배치 번호로): 처음 찾은 배치의 제품·공정(지정 공정 → 수율 기록 공정)이
  범위, 범위 안 요청 배치가 모두 `focus_row_ids`. DB에 없는 번호는 `missing_batch_nos`, 있지만 범위 밖(다른 제품·공정 기록 없음)은
  `excluded_batches`(번호 → 사유). 찾은 배치가 없으면 수율이 기록된 최근 배치 범위. 값이 전부 없는 열도 남겨
  "측정값 누락"을 "없는 변수"와 구별한다 (RCA `build_context`는 기존대로 빈 열을 버린다).
- `build_batch_contexts(batch_nos, max_groups=3)` → `BatchContextSet`(Chat): 배치를 (제품, 공정) 그룹으로 묶어 그룹마다
  `build_batch_context`와 같은 규칙으로 컨텍스트 1개. 그룹 수를 넘는 배치는 `excluded_batches`. 배치가 없으면 빈 목록
  (지식 질문 — DB 조회 없음).

### 툴 목록
`build_investigation_tools(context_key)` = 조회·계산 6개 + 통계 6개. 따로 쓰려면 `build_context_tools` / `build_stats_tools`.
여러 제품·공정 컨텍스트를 다루는 에이전트(Chat)는 `build_cross_scope_tools(contexts_key)`로 `compare_across_products`를 더한다.
Chat은 사건 툴(`build_case_tools(cases_key, exclude_key)`·`build_my_tasks_tool(tasks_key)`)도 붙인다 — 서비스가 넣은 사건 목록·처리 대기를 state에서 읽기만 한다.

| 툴 | 화면 용도 |
|---|---|
| `get_focus_batch` | 조사 배치 카드 값(설비, 작업 시각, 수율, 하한, 부족분, 주성분 로트)과 비교 범위 |
| `get_batch_values` | 여러 배치 값을 나란히 + 평소 값 — 유사 사례 비교 표 (최대 10배치) |
| `get_batch_records` | 숫자가 아닌 기록 — 5 Why 근거 (정지 사유 null = 기록 없음) |
| `find_batches` | 같은 주성분 로트·설비를 쓴 배치 — 유사 사례 후보 |
| `compare_batches` | 기준 배치 대비 차이 (`diff = 대상 − 기준`, `pct_change`). 값이 없으면 `diff=null` + `missing` |
| `aggregate_values` | 배치들(또는 최근 n개)의 mean·median·min·max. 결측은 빼고 `n_used`·`n_missing`·`missing_batches` |
| `list_variables` | 쓸 수 있는 변수 이름 확인 (다른 툴 전에) |
| `compare_to_usual` | 이번 값 vs 평소 값(비교 배치 중앙값) — 근거 자료 표, RCA 근거, 유효성 카드 |
| `detect_outliers` | Z·IQR 이상치 — 가설 후보 |
| `correlate_with_outcome` | Spearman + Holm — 수율과의 관계 확인 |
| `compare_groups` | Mann-Whitney + Holm — 그룹 비교, 조치 전후 |
| `rank_factors` | RF + SHAP — 영향을 준 인자 |
| `compare_across_products` | 다른 제품·공정 배치와 **기록값만** 나란히 (`base_scope`·`scope`·`same_scope`). 평소 값·통계 없음 |
| `search_regulation` | KGMP 고시 검색 — 문서 근거 (검색 문서·문서 위치·원문 발췌·chunk_id) |
| `search_literature` | 수율 일탈 원인 논문 검색 (영어) — 메커니즘 근거 (논문 제목·저자·쪽·발췌·chunk_id). RCA 5 Why 자재·측정·환경 가설 전용 |
| `get_past_cases` | 지난 사건의 근본원인·실제 수행한 CAPA. 배치를 주지 않으면 **종결된 가장 최근 사건**(보던 배치 제외, RCA만 승인된 진행 중 사건은 아니다). 진행 중 사건(`in_progress`)은 배치를 지목했거나 종결된 사건이 없을 때만. Chat |
| `find_similar_cases` | 근본원인이 비슷한 **다른 배치의** 사건. 채택 원인과 연결된 변수(사건의 `factors`)가 기준 배치와 겹치는지로 찾는다 — 6M·제품이 달라도 찾고 `same_product`로 구별. 승인된 사건 `cases`, 승인 전 `draft_cases`. 없으면 `no_results` + `reason`. Chat |
| `get_incident_status` | 사건 진행: 화면 상태·다음 처리 역할, RCA 결과(확정 \| 초안(승인 전)), CAPA 조치 담당자·기한·수행, 유효성 평가(승인 \| 초안)·평가 배치, 완료보고서. Chat |
| `get_my_tasks` | 질문자가 담당자인 사건 중 내 역할의 처리 대기 (보고서 관리 카드 기준). Chat |
| `search_sop` | 사내 SOP 검색 — 작업 절차·기준, 원인별 CA·PA 작성 기준 표, 유효성 판정 규칙 (SOP 제목·절 경로·`section`(절차·사례)·발췌·chunk_id). CAPA·Chat |

### 규칙
- **에이전트 state는 에이전트마다 정의한다.** 공용 툴은 state에서 컨텍스트 키 하나만 읽는다:
  `build_stats_tools("rca_context")`. state의 다른 필드가 바뀌어도 툴은 그대로다.
- 계산 로직은 `analysis.py`(state·LangChain 무관)에 두고, `stats_tools.py`는 얇은 래퍼만. 테스트도 계산층 위주.
- 결과는 JSON 문자열. 변수마다 `label`·`unit`·`category_6m`을 붙이고 반올림·top-k로 줄인다. `skipped`·`warnings`·n은 항상.
- 입력 오류(`StatsInputError`, `ContextLookupError`) → `ToolException`(`handle_tool_error=True`)
  → ToolMessage(status="error")로 LLM에 돌아가 재시도.
  메시지는 `[code] 설명` 형식(`_tooling.format_tool_error` / `parse_tool_error`). code: `batch_not_found`(DB에 없음),
  `batch_out_of_scope`(분석 범위 밖), `unknown_variable`, `invalid_input`, `search_unavailable`. 에이전트는 code로 상태를 구별한다.
- **결측은 0으로 계산하지 않는다.** 값이 없으면 `null` + `missing`(배치·변수)으로 돌려준다.
- 조회 툴은 표에 있는 배치만 본다 (같은 제품·공정 최근 배치 + `include_order_ids`). 그 밖의 데이터가 필요하면
  툴에서 DB를 열지 말고 서비스가 컨텍스트에 더 적재한다.
  state에 컨텍스트가 없는 것은 그래프 구성 오류라 `RuntimeError`로 그대로 올린다.
- `search_regulation`: 벡터 저장소 미설정·장애 → `ToolException("[search_unavailable] …")`(도구 실패),
  검색은 됐지만 맞는 조항 없음 → `status: "no_results"`(결과 없음), 있으면 `status: "ok"`.
  `KGMP_SEARCH_MIN_SCORE`를 주면 그 미만 점수는 버린다. 제조지시서는 아직 미적재 (SOP는 `search_sop`).
- `search_literature`: 같은 결과 형식·오류 규약(`source: "literature"`, `[search_unavailable]`, `no_results`), 하한 `REASON_SEARCH_MIN_SCORE`.
  CAPA·Chat에는 붙이지 않는다 (조치 근거 정본은 KGMP, 논문의 원인 설명은 RCA 결과로 넘어간다).
- `search_sop`: 같은 결과 형식·오류 규약(`source: "sop"`, `[search_unavailable]`, `no_results`), 하한 `SOP_SEARCH_MIN_SCORE`.
  결과마다 `section`(`절차` | `사례`). 사례는 지난 일탈의 기록이라 이 배치의 사실이 아니다.
- 진행 단계는 노드에서 `emit_step(stage, text, **data)` — custom 스트림 → `AgentService`가 SSE `message`(type=custom)로 전달.
  백그라운드 실행(`AgentService.run_state`)은 `on_custom`으로 받아 이벤트마다 `rca_agent_run.steps`에 저장한다.
  반환된 `AgentStep`은 state(`steps`)에도 쌓는다. 로그에는 남기지 않는다.
- 결과 저장(rca_hypothesis·rca_five_why·capa_action 등)은 그래프가 아니라 서비스가 최종 state로 한다.

## RCA Agent — `app/agents/rca/`, `app/services/rca_service.py`, `app/api/v1/rca.py`

수율 일탈·이상 발생보고서의 근본원인을 6M 가설 → 가설별 5 Why → 우선순위로 분석한다.
화면: 4 진행, 5·10 결과, 13 근거 자료.

### 그래프 (진행 단계 = 화면 4의 6단계)
```
START → gather(1) → hypothesize(2) ─Send×N→ five_why(3) → relate(4) → consolidate(5) → prioritize(6) → draft → END
```
| 단계 | 노드 | 방식 |
|---|---|---|
| 1 데이터 분석·모델 학습 | `gather` | 결정적. 전체 인자 compare_to_usual(`compare_deviations`) → rank_factors(`fit_model`, RF+SHAP) + focus 기록 + 유사 사례 → `Screening`(학습 정보 `model: ModelFit`) |
| 2 가설 세우기 | `hypothesize` | LLM 구조화 + `normalize_hypotheses`: 6M 칸 6개 보장, 범주당 2개·전체 8개, 없는 변수 제거, 데이터 없는 범주는 `data_gap` 자리 가설 |
| 3 5 Why | `five_why` | 가설마다 서브그래프(`five_why.py`): 6M별 playbook 툴 ReAct → 구조화 → `verify_chain`. `data_gap` 가설은 LLM 없이 미확인 |
| 4 수율과의 관계 | `relate` | 결정적. 모든 가설의 핵심 변수를 한 Holm family로 Spearman + Mann-Whitney(하한 미만 vs 이상) |
| 5 겹치는지 확인 | `consolidate` | LLM이 같은 메커니즘의 가설을 원인 그룹으로 묶음 (`normalize_groups`로 누락·중복 정리) |
| 6 원인 순위 | `prioritize` | `scoring.score_hypothesis` + LLM 판정 제안 + `scoring.guard_status` → 채택 그룹에 R1..Rn |
| 6 보고서 | `draft` | 보고서 서술 칸 LLM 1회 + 근거 행·결과 결정적 조립 → `RcaResult` (새 단계 번호 없이 6단계) |

### 진행 문구 (화면 4 — FE는 받은 문구를 그대로 보여 준다)
- 노드는 일을 **시작할 때** `emit_step(stage, PHASE_LABELS[phase], event="start", phase=…)`, **끝날 때**
  `event="done"`(문구 = `progress_text`)을 낸다. phase: `compare`·`train`(1), `hypothesize`(2), `five_why`(3), `relate`(4),
  `consolidate`(5), `prioritize`·`draft`(6). 0단계 `load`(컨텍스트 적재)는 이벤트 없이 스텝이 0개일 때의 문구다.
- 시작 문구의 정본은 `app/schemas/rca.py`의 `PHASE_LABELS`("지금 하는 일"), 완료 문구는 `app/agents/rca/progress_text.py`("한 일").
  완료 문구 예: `과거 13배치와 비교: 24개 항목 중 8개가 평소와 달라요`, `모델 학습 완료(14배치, 항목 27개): 영향이 큰 항목은 …이에요 (참고용)`,
  `5 Why, 자재 '…': 3단계 중 3단계를 근거로 확인했어요`, `통계 검정: 항목 n개 중 m개가 수율과 유의한 관계예요`, `유력한 원인 1개를 찾았어요: R1 …`.
- 예외 문구: 모델 학습 실패(`StatsInputError`) → 건너뜀(분석은 계속, `Screening.model` None), 학습 30배치 미만(`importance.FEW_ROWS`)
  또는 OOB R² < 0.1(`WEAK_OOB_R2`) → `ModelFit.for_reference` → 끝에 "(참고용)". 5 Why는 `outcome`(`confirmed`·`unconfirmed`·
  `data_gap`·`error`)마다 다른 문구, 검정할 항목 없음 → 건너뜀, 채택 원인 없음 → "근거가 충분한 원인을 찾지 못했어요".
- 사실 규칙: "학습"은 RF에만(LLM은 학습하지 않는다), 숫자는 그 실행의 계산값만, 중요도는 "영향이 큰 항목"까지만(원인 아님),
  승인 전이라 "확정" 금지. 값을 채운 뒤 70자 이내(`progress_text.MAX_TEXT`, 긴 제목은 `…`). 문구·값은 로그에 남기지 않는다.

### 근거 규칙 (`verify_chain`, 결정적)
- Why의 evidence는 `tool_call_id`가 **이 5 Why 루프에서 성공한 툴 호출**을 가리킬 때만 stat/record/document 근거가 된다
  (툴 이름·변수·배치·`EvidenceRef`를 서버가 붙인다). 없는 ID·오류 호출이면 `domain`으로 내린다.
- `확인`은 domain이 아닌 근거가 1개 이상일 때만. 아니면 `추정`. 근거가 없으면 5단계 전에 멈추고 `stop_reason`.
- 논문(`search_literature`, `LITERATURE_TOOLS`)은 document 근거로 붙어 보고서 `evidence_ref`에 나오지만 **`확인`에는 세지 않는다**
  (`five_why.confirms`). 논문은 일반 메커니즘이라 이 배치의 사실이 아니다 → 근거 점수(`n_confirmed`)도 오르지 않는다.
  툴은 playbook의 `자재`·`측정`·`환경`에만 준다 (논문이 습도·수분·부형제만 다룸).
- 이 배치에서 직접 잰 비교시험 값(개방 대 밀폐 대기 수분·배출력)은 `TRIAL_HINT`로 `자재`·`방법` playbook에 안내한다.
  `get_batch_values`로 읽은 성공 호출이라 흡습 경로의 `확인` 근거가 된다 (논문과 달리).
- 표현 규칙 `CONFIRMED_CHAIN_RULE`(five_why·consolidate·prioritize·report 프롬프트 공용): 확인 Why로 이어진 고리는
  '가능성'·'확정할 수 없다' 없이 단정형으로, 확인 못 한 점은 `stop_reason`·`limitations`에 따로. 판정 로직은 그대로다.
- 판정 가드: 데이터 없음 → 미확인, `채택`은 확인 Why ≥ 1 그리고 점수 ≥ `ADOPT_THRESHOLD`(0.45), 근거 없는 `기각` → 보류.
  점수 가중치는 `scoring.WEIGHTS` (근거 .40, 이탈 .25, 수율 관계 .20, 중요도 .15).

### 실행 (백그라운드)
```
POST /api/v1/rca/{incident_id}  → RcaService.start  [tx] incident FOR UPDATE, 상태·실행 중·CAPA 검사 → rca_agent_run(running) → 202
  rca_runs.spawn(_execute)       [tx] build_context → AgentService.run_state("rca", {rca_context: ctx})
                                   └ emit_step 이벤트마다 [tx] rca_agent_run.steps에 append
                                 [tx] 결과 저장 + run done + incident 'RCA 보고서 작성 중'
GET  /rca/{id}/events   → steps를 접은 스냅샷(stage·stage_label·6M 칸·5 Why done/total)을 SSE로 (연결 직후 1번 + 바뀔 때마다, 끝나면 [DONE])
GET  /rca/{id}          → 저장된 결과 + 컨텍스트로 인자 차트 재구성 + 한 일 목록(steps)
GET  /rca/{id}/evidence?category_6m=방법
```
- `rca`는 `Agent(chat=False)`로 등록한다. `/agents` 목록에 안 나오고 `/agents/rca/invoke|stream`은 404
  (입력 state 없이 실행되는 것을 막는다). 대화 메모리(checkpointer)도 붙이지 않는다.
- **트랜잭션 예외**: RCA는 요청 단위 `DbSessionDep`를 쓰지 않고 `Database.transaction()`으로 단계마다 짧게 커밋한다.
  LLM이 도는 수 분 동안 트랜잭션을 열어 두지 않고, 진행 단계를 바로 보여 주기 위해서다. repository는 여전히 commit하지 않는다.
- 시작 가능 상태: `RCA 진행 중`, `RCA 보고서 작성 중`. 실행 중·CAPA 계획 있음 → 409. 조사자는 body → 기존 보고서 → 승인자 → 보고자.
- 실패 → `failed` + 오류 step, 종료 시 남은 실행 → `cancelled` (lifespan `rca_runs.cancel_all()`).
  오류 step 문구는 할 일을 알린다: `오류로 분석이 멈췄어요` / `시간이 초과돼 분석이 멈췄어요` / `분석이 취소됐어요` + `. 다시 시작해 주세요`.
  `RCA_RUN_TIMEOUT_SECONDS`가 지나도 running인 실행(워커가 죽은 경우)은 시작·진행 조회 때 `failed`로 정리한다.
- 다시 분석: 가설·5 Why·근본원인·조사 데이터는 교체하고 `root_cause:*` 편집 기록도 지운다.
  보고서 서술 칸은 `rca_report_field_edit`에 있는 칸(사람이 고친 칸)이면 덮어쓰지 않는다.
- 담당부서(`rca_report.department`)는 LLM이 쓰지 않는다. 발생보고서의 관할 부서(`incident_report.department`, 승인 필수 칸)를
  `InvestigationContext.focus.department` → `RcaResult.department`로 그대로 옮긴다. 사람이 고친 부서는 다시 분석해도 유지한다.
- 설정: `RCA_MAX_TOOL_CALLS_PER_HYPOTHESIS`(configurable `rca_max_tool_calls`), `RCA_MAX_CONCURRENCY`(동시 5 Why 수), `RCA_RUN_TIMEOUT_SECONDS`,
  `RCA_PROGRESS_POLL_SECONDS`(진행 SSE의 DB 확인 간격).

### 결과 응답의 값
- **숫자는 저장된 표시 문자열에서 뽑는다** (`screening.split_value`): `Factor.current_number`·`usual_number`, `CauseCandidate.value_number`·`value_unit`.
  지금 DB로 다시 계산하면 분석 뒤 배치가 늘었을 때 `"48분"`과 어긋난다. 숫자 하나로 못 나누거나 단위가 다르면 null.
- `similar_cases[].rows`: 공정 수율 → 영향을 준 인자 → 주성분 로트(`*_text`). `diff` = 이번 − 사례, 결측이면 null.
- 관련 원인은 DB에 `"R1,R2"` 한 칸, 응답은 배열 (`wf.related_causes`). 근거 자료 표의 열 제목은 `current_label`·`usual_label`.

### 진행 구독 (SSE) — 실행과 분리
- **SSE는 DB에 저장된 진행 기록(`rca_agent_run.steps`·status)만 보낸다.** 그래프의 진행 이벤트는 전부 `on_custom`이
  이벤트마다 저장하고, 구독은 그것을 `fold_progress`로 접어 보낸다. 그래서 실시간으로 보던 화면과 페이지를 벗어났다
  다시 들어와 받은 화면이 정의상 같다. 워커 메모리에서 SSE로 바로 밀어 주는 경로를 만들지 않는다.
- 구독이 끊겨도 분석(`rca_runs`)은 계속된다. 분석 태스크와 SSE 연결은 서로를 모른다.
- `fold_progress`: `stage` = 지금까지 나온 가장 큰 단계(0~6), `stage_label`("지금 하는 일") = **가장 최근 시작 이벤트**의 `phase` 문구
  (그 phase가 지금 단계일 때만; 5 Why는 동시에 돌아 `five_why_done/five_why_total`로 채운다). 실행이 끝나면 `분석 완료`,
  실패·취소면 `분석 중단`. 시작 이벤트가 없는 이전 기록은 단계의 기본 문구(`STAGE_LABELS`).
  시작 이벤트는 한 일 목록(`steps`)에서 뺀다(`_shown_steps`). 2·6단계 칸·5 Why 수는 `cells`가 있는 완료 이벤트로만 바꾼다
  (시작·보고서 이벤트가 개수를 0으로, 칸을 '결과'로 바꾸지 않게). `stage` 번호와 6M 칸 상태값(`CellStatus`)은 FE가 검사하므로 바꾸지 않는다.
- `RcaService.watch_progress`: 첫 스냅샷을 먼저 읽어 404를 스트림 전에 낸다 → `RCA_PROGRESS_POLL_SECONDS`마다
  가벼운 표식(`progress_marker`: run_id·status·steps 수·경과 초)만 보고, 바뀌었을 때만 전체 run을 읽는다.
  틱마다 짧은 트랜잭션, 스트림 동안 세션을 붙잡지 않는다. 오래된 running 정리는 경과가 타임아웃을 넘었을 때만.
- 형식: `retry: 3000` → `data: {"type": "progress", "content": RcaProgressResponse}`(매번 **전체 스냅샷**) …
  → 실행이 끝나면 `data: [DONE]`. 변화가 없으면 15초마다 `: ping`. 한 연결은 최대 600초, 지나면 `[DONE]` 없이 닫혀
  EventSource가 재연결하고 스냅샷부터 다시 받는다.
- 경과 시간은 `run.elapsed_sec`(DB 시계 기준). 브라우저 시계가 틀려도 어긋나지 않는다.

### 테스트
- 그래프: `tests/agents/rca/fake_model.ScriptedModel`(bind_tools·with_structured_output만 흉내)로 LLM만 대본으로 바꾸고 툴·통계는 실제로 돈다.
  `test_graph.py`가 진행 이벤트 순서(시작 → 완료, phase)·문구의 숫자·예외 문구(학습 생략·참고용·5 Why 오류·원인 없음)를,
  `test_progress_text.py`가 문구 빌더(70자·줄임표)를 확인한다.
- API: `tests/db/test_rca.py`는 대본 RCA 그래프를 `get_agent_registry` override로 넣고 `rca_runs.wait(incident_id)`로 끝을 기다린다.
  진행 SSE의 이탈·재진입은 `asyncio.Event`로 멈추는 대본 그래프 + `RcaService.watch_progress` 직접 소비로 확인한다
  (httpx `ASGITransport`는 끝나지 않는 스트림을 점진적으로 읽지 못한다).

## CAPA Agent — `app/agents/capa/`, `app/services/capa_agent_service.py`, `app/api/v1/capa_agent.py`

RCA 채택 원인(R*)마다 시정조치(CA)·예방조치(PA) 초안과 유효성 평가 계획을 쓰고, CAPA 보고서 승인 뒤 조치 수행 기록이
모두 들어오면 조치 후 배치로 유효성 평가 **초안**을 쓴다. **사람의 단계별 검토 없이 자동으로 돈다.** 사람은 보고서 단위로만
판단한다 (CAPA `PATCH /capa/{id}`·승인, 유효성 평가 편집·승인, CAPA 보고서 승인, 완료보고서 승인).

### 흐름 (안 하나 = 원인 × 조치 유형 = thread 하나)
```
START → write(초안) → review ─승인→ write(평가 계획) → review ─승인→ execute ⟨조치 대기⟩
          ↑   │          └─반려(사유)→ write (같은 단계)        │ 조치 수행 기록이 모두 들어옴
          │   └─실패→ hold ⟨재시도 대기⟩ ─재시도─┐               ▼
          └──────────────────────────────────────┘   write(유효성 평가) → review ─승인→ END
```
| 부분 | 방식 |
|---|---|
| `write` 서브그래프 (`write.py`) | `research ⇄ tools`(단계별 툴만 bind, `CAPA_MAX_TOOL_CALLS_PER_ACTION`) → 구조화 출력 `*Draft` → `check`(결정적 검증). 거부되면 `feedback`을 달아 다시 (`MAX_ATTEMPTS`=3), 넘으면 실패 |
| 툴 | 공용 `build_investigation_tools("capa_context")` + `search_regulation` + `search_sop` (초안·평가 계획 단계) |
| `review`·`hold`·`execute` | `interrupt()`로 멈춘다. 서비스가 `Command(resume=ReviewAnswer)`로 잇는다. 자동 흐름은 검토 대기를 바로 승인한다 (`reviewer_id` NULL) |
| 유효성 평가 (`evaluation.py`) | 판정은 결정적: 조치 후 배치(같은 제품·공정, 일탈 배치 뒤, 최대 `MAX_EVAL_BATCHES`=5) 없음 → 판단 보류, 모두 하한 이상 + 평균 수율 > 일탈 배치 → 유효, 그 밖 → 미흡. LLM은 판정을 설명만 한다 |

- `Agent(chat=False, memory=True)`: `/agents/*`에 안 나오고, 흐름이 멈춘 곳·버전·승인 내용은 공용 checkpointer thread에 남는다.
  큰 컨텍스트(`capa_context`)는 쓰는 동안만 state에 두고 `write`가 비운다 — 서비스가 실행·재개마다 다시 넣는다.
- 흐름 위치는 thread가, 결정은 검토 이력(`capa_action_revision`)이 정본이다. 어긋나면(워커가 중간에 죽음) 다음 시작이 `plan_flow`로 맞춘다.

### 검증 규칙 (`verify.py`, 결정적)
- 문서 근거: 인용한 `chunk_id`가 **이번 실행에서 성공한 문서 검색(`search_regulation`·`search_sop`) 결과**에 있을 때만 인정
  (RCA `verify_chain`과 같은 원리). 라벨·위치는 서버가 붙인다. `warning` 구절은 인용 불가.
  근거는 `CapaEvidence`(= `EvidenceRef` + `source`(kgmp | sop)·`excerpt`)로 저장한다. Qdrant strict mode라 인덱스 없는
  `chunk_id`로 원문을 다시 찾을 수 없어서, CAPA 분석 화면 '문서 근거'의 원문 발췌는 인용할 때 남긴 값이 정본이다.
- SOP 사례 구역(`section: "사례"`, 지난 일탈 851·717의 원인·CA·PA)은 직접 근거(`chunk_ids`)로 쓸 수 없고(`DraftRejected`)
  참고 사례(`reference_chunk_ids`, 라벨 `(참고 사례)`)로만 쓴다. 참고 사례는 시정조치·예방조치 모두 쓸 수 있다.
  인용한 SOP 절차의 수치(예: 개방 3분 이내)는 근거 있는 값이라 "Agent 제안 수치"로 표시하지 않는다.
- 수치: 입력(근거 원인·승인된 조치·인용 원문)에 없는 수치는 "Agent 제안 수치"로 표시한다 (프롬프트만으로 환각을 막을 수 없다).
  표시 문구는 `capa_action`에 복사돼도 사실이어야 하므로 상태("승인 대기")를 말하지 않는다.
- 유효성 평가 판정은 `EvalFacts` 값을 그대로 쓴다. 틀린 인용·형식은 `DraftRejected` → `feedback`으로 다시 쓰게 한다.

### 프롬프트 방향 (`prompts.py`)
- 근거는 **사내 SOP 먼저**(`search_sop` — 원인별 CA·PA 작성 기준 표, 작업 절차), KGMP는 규정 보강용.
- CA = 원인을 지금 없애거나 영향을 막는 **현장 행동**(①②③ 여러 단계 가능), PA = 다음 배치부터 **바꾸는 작업 방식**.
  **기록 추가만으로 된 조치는 쓰지 않는다** (기록은 행동·작업 방식에 덧붙인다).
- 채택된 원인의 유보 문구("가능성", "확정할 수 없다")는 조치 대상을 바꿀 이유가 아니다 (`CAUSE_NOTE`). 확인 안 된 점은 rationale에.
- 이 배치의 개방/밀폐 비교시험 값(`ipc_powder_trial_*`)은 초안·평가 계획에서 `get_batch_values`로 읽어 risk_desc·rationale에
  인용한다 (`TRIAL_NOTE`, 툴 결과라 Agent 제안 수치가 아니다). 원인 서술의 유보 문구는 risk_desc에 옮기지 않는다.
- SOP의 '치핑' = 데이터의 '선별 불량' (`TERMS_NOTE`). SOP 사례 구역은 형식 참고, 인용은 참고 사례로만 (`CASE_NOTE`).
- 평가 계획은 서버의 결정적 판정 규칙(`EVAL_RULE`, `evaluation.MAX_EVAL_BATCHES`)을 알고 수율 기준을 합격기준에 넣는다.
  같은 문장이 수치 검증 입력(`evaluation_lines`)이라 그 수치는 Agent 제안 수치가 아니다.

### 실행 (자동 시작)
```
[RCA 보고서 승인] ─커밋 뒤 on_approved→ start_after_approval → start_auto   (CAPA 보고서 작성 중)
   초안 → 평가 계획 → 확정: capa_plan + capa_action (담당자 = 공정 엔지니어(없으면 품질 담당자),
   부서 = 발생보고서 부서(없으면 RCA 보고서 부서), 기한 = 오늘 + 30일, 합격기준 = Agent 제안) + `CAPA 완료` 알림(공정 엔지니어·품질 담당자)
[CAPA 승인 (CapaService.approve)] → CAPA 진행 중 (조치 수행 대기 — 현장이 capa_action.actual_done_date 등을 넣는다)
[watch_capa_actions: 모든 조치에 actual_done_date(또는 status '완료')] → evaluate_done_actions
   (시연 조치 API는 기다리지 않고 커밋 뒤 start_evaluation을 바로 부른다)
   조치 status '완료' → start_auto
   유효성 평가 → capa_action 평가 결과·판정 + capa_eval_batch → capa_effectiveness_review 초안(종합 판정·근거 요약)
   + `유효성 평가` 알림(공정 엔지니어·품질 담당자). 사건은 CAPA 진행 중 그대로
[유효성 평가 승인 (EffectivenessService.approve)] → 완료보고서 작성 중
[CAPA 보고서 승인 (CapaService.approve_report)] → 완료보고서를 승인할 수 있음 (상태 그대로)
```
- 사건 상태는 보고서 서비스(사람의 승인)만 바꾼다. CAPA Agent 서비스는 수행 기록이 모두 들어온 조치를 `완료`로 바꾸고
  (`_mark_executed`) 평가 초안을 쓸 뿐이다 (`_draft_evaluation`). 초안은 **빈 칸만** 채운다 — 품질 담당자가 먼저 저장한 값은 덮어쓰지 않고,
  평가 의견(`review_opinion`)은 쓰지 않는다.
- **모든 조치가 `완료`일 때만 유효성 평가를 시작한다.** 검사는 `_begin` 한 곳이라 `POST /capa/{id}`·감시·자동 반복이 모두 지난다
  (409 `capa_actions_pending`). 이미 평가한 안은 다시 쓰지 않는다.
- `start_auto`는 `AUTO_ROUNDS`(4)번까지 쓰기 → 자동 승인 → 다음 단계를 반복한다 (실패한 안 재작성 1번 포함). 그래도 실패하면 멈추고 `POST /capa/{id}`.
- `start_after_approval`의 실패는 로그만 남긴다 (승인 응답을 깨지 않는다). 놓친 사건은 lifespan 태스크
  `watch_capa_actions`가 `ACTION_POLL_SECONDS`(30초)마다 다시 찾는다:
  `draft_missed_approvals`(작성 중인데 CAPA 보고서·실행 기록이 없음), `evaluate_done_actions`(진행 중이고 모든 조치에 수행 기록이 있는데
  평가 이력이 없고 마지막 실행이 실패하지 않음).
  실패한 실행은 감시 대상이 아니다 → `POST /capa/{id}`.
- **트랜잭션 예외**: RCA와 같이 `Database.transaction()`으로 단계마다 짧게 커밋한다. 같은 사건의 변경은 행 잠금으로 순서를 맞춘다.
- 실행은 `capa_runs`(`app/services/background.RunManager`, RCA와 공용 부품)로 워커 안에서 돌고, 종료 시 `capa_runs.cancel_all()`.
  `CAPA_RUN_TIMEOUT_SECONDS`는 **진행 기록 없이** 지난 시간이다 (전체 경과 시간 아님).
- `start`·`approve`·`reject`·`finalize`(사람 검토·확정)는 HTTP로 열지 않는다. 테스트·운영 도구용.
- 설정: `CAPA_MAX_TOOL_CALLS_PER_ACTION`, `CAPA_MAX_CONCURRENCY`(동시에 쓰는 안 수), `CAPA_RUN_TIMEOUT_SECONDS`.

### API
| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/capa/{incident_id}` | 자동 흐름 다시 시작 (202). 이 배치의 품질 담당자만. 쓸 안 없이 확정만 했으면 `run`은 null |

- 409 `code`(`CapaConflictError`): `capa_invalid_status`(사건 상태), `capa_running`(작성 중), `capa_nothing_to_write`(할 일 없음 —
  CAPA 보고서가 이미 있거나 모두 처리됨), `capa_actions_pending`(끝나지 않은 조치가 있음). `capa_running`·`capa_actions_pending`은
  유효성 평가 승인에서도 난다. `capa_report_pending`(CAPA 보고서 승인 전)은 완료보고서 승인에서 난다.
  `capa_not_waiting`·`capa_stale_revision`·`capa_flow_mismatch`·`capa_not_approved`·`capa_finalized`는 HTTP로 열지 않은 사람 검토·확정 메서드에서만 난다.
- 같은 prefix(`/capa`)의 보고서 조회·저장·승인은 `app/api/v1/capa.py` (메서드가 달라 겹치지 않는다).

### 테스트
- 그래프: `tests/agents/capa/` — `fake_model.ScriptedCapaModel`(대본 LLM) + 실제 툴·검증 + `InMemorySaver`. 사람 결정은
  `Command(resume=ReviewAnswer)`. `test_flow`(흐름·interrupt), `test_verify`(인용·수치 표시), `test_evaluation`(판정).
- 서비스·API: `tests/db/test_capa.py`(실제 DB + 실제 CAPA 그래프 + 대본 LLM — 자동 흐름·확정·유효성 평가·충돌·재시도·놓친 사건),
  `tests/db/test_capa_api.py`(`POST /capa/{id}` 권한·409).

## Chat Agent (물어보기) — `app/agents/chat/`, `app/services/chat_service.py`, `app/api/v1/chat.py`

운영 값 조회·배치 간 비교·통계·전문 지식(KGMP 규정·사내 SOP)·지난 사건·사건 진행 질문에 답한다. 한 대화(thread) 안에서 배치
질문과 배치와 무관한 지식 질문을 섞어도 맥락이 이어지고, 여러 배치(여러 제품 포함)를 다룰 수 있다. 공정 엔지니어·품질 담당자가
같이 쓰며 답의 관점만 역할에 맞춘다. 조회만 한다 (편집·승인 요청은 화면을 안내). 추천 질문은 범위 밖.

### 그래프
```
START → understand → resolve ─┬→ answer_directly ──────────┐
                              └→ agent ⇄ tools → respond ───┴→ finalize → compact → END
```
| 노드 | 방식 |
|---|---|
| `understand` | LLM 구조화 출력 `ChatPlan` (intent·질문에 **명시된** 배치·기준·공정·지표·원인 요인·`batch_ref`·확인 질문). 입력: 요약 + 최근 대화 + 세션. `SKIP_STREAM_TAG`. 배치 없는 cause인데 '저번에·지난번' 표현이면 `apply_history_hint`가 history로, '비슷한·유사한' + '배치·사례·사건' 표현이면 `apply_similar_hint`가 similar로 바로잡는다 |
| `resolve` | 결정적 `targets.resolve_targets(plan, session, data)` → 대상 확정 + 배치 상태 issue + 활성 컨텍스트 + 경로 |
| `answer_directly` | 결정적 문장을 `emit_answer`로 (확인 질문, 요청 배치가 모두 없음/범위 밖, 원인 요인 데이터 없음 → "확정할 수 없습니다") |
| `agent` ⇄ `tools` | 공용 툴 12개 + `compare_across_products` + 사건 툴 4개(`get_past_cases`·`get_incident_status`·`find_similar_cases`·`get_my_tasks`) + `search_regulation` + `search_sop` ReAct (배치 데이터가 없으면 문서 검색 2개·사건 툴 4개만, `BATCHLESS_TOOLS`; 배치를 쓰지 않은 지난 사건 질문은 `PAST_ONLY_TOOLS`). 프롬프트는 질문자 역할(`asker_role`)로 답의 관점을 정한다 (`prompts.role_note`). 문서 검색 결과(KGMP·SOP)가 `sources`가 된다. 툴 루프는 `work`에 쌓는다. `SKIP_STREAM_TAG`, 툴 호출마다 `emit_step`. 예산 `CHAT_MAX_TOOL_CALLS` |
| `respond` | 툴 결과로 최종 답 LLM 1회 — **이 노드 토큰만** SSE `delta`로 나간다 |
| `finalize` | 결정적. 성공한 툴 결과에서 `sources`·`issues`·`comparisons` → `ChatResult`, 세션 갱신(`update_session`), 대화에 질문·답 추가, 턴 임시 값 비우기 |
| `compact` | 대화가 `CHAT_MEMORY_MAX_TOKENS`(근사)를 넘으면 최근 `CHAT_MEMORY_KEEP_TURNS`턴만 남기고 이전 대화를 기존 요약과 합쳐 다시 요약(LLM 1회, `SKIP_STREAM_TAG`) → 접은 메시지 `RemoveMessage`. 실패하면 경고 로그(`error_type`)만 남기고 다음 턴에 다시 시도. `result`를 비운다 |

### 세션 (checkpointer, `thread_id` 단위)
| 구분 | 필드 | 내용 |
|---|---|---|
| 세션 | `messages` | 대화만 — 턴마다 질문 + 최종 답. 툴 루프(`work`)는 넣지 않는다 |
| 세션 | `summary` | `compact`가 접은 이전 대화 요약 (배치·비교 방향·확인된 수치·확정 못 한 원인·인용 규정을 남기게 한다) |
| 세션 | `session` | `ChatSessionMemory`(dict로 저장): `focus`(지금 대상: 배치·기준 배치·공정·지표·intent), `interest`(관심 배치 ≤20, 오래 안 본 것부터 밀어냄), `recent_sources`(≤5), `turn` |
| 턴 입력 | `question`, `chat_contexts`, `missing_batch_nos`, `excluded_batches`, `past_cases`(사건 목록), `asker_role`·`my_tasks`(질문자 역할·처리 대기) | 서비스가 `nodes.turn_input()`으로 넣는다 (임시 값 초기화 포함) |
| 임시·출력 | `chat_context`, `work`, `plan`, `targets`, `issues`, `case_exclude` / `result` | `finalize` / `compact`가 비운다 — 큰 컨텍스트·툴 결과·pydantic 출력이 세션에 남지 않는다 |

- 실행은 `durability="exit"`: 턴이 끝날 때 한 번만 저장한다. 턴이 실패하면 LangGraph가 실패 지점 state를 저장하지만
  대화·세션 필드는 바뀌지 않았고, 다음 턴 입력(`turn_input`)이 임시 값(`work` 등)을 먼저 비운다.
- 관심 배치·focus는 구조화 필드라 압축과 무관하게 보존된다. 압축되는 것은 자연어 대화뿐이다.
- 대상 결정: 질문에 쓴 배치가 우선. 없으면 `batch_ref` — `focus`(이전 대상·**비교 방향 그대로**), `interest_all`("지금까지 본 배치
  모두" → 관심 배치), `none`(규정·일반 지식). 지식 질문(knowledge/other)은 배치 없이 답하고 **focus·관심 배치를 바꾸지 않는다**
  ("850·851 비교 → 규정 질문 → 그럼 평균 타정 압력은?"이 다시 850 기준 851 비교로).
- 이전 intent가 compare면 "그럼 평균 타정 압력은?"(lookup)도 compare로 이어간다. 대상이 두 제품·공정에 걸치면 `cross_scope`
  → `compare_across_products`(기록값만, 통계 비교 없음을 답에 밝힌다).
- 서비스(`ChatService.prepare`)가 질문에서 배치 번호 후보를 정규식으로 뽑아(`extract_batch_candidates`, 최대 10개,
  `10개`·`97%`·`2021년`처럼 단위가 붙은 수 제외) 세션의 관심 배치와 합쳐 `build_batch_contexts`로 적재한다.
  둘 다 없으면 적재하지 않는다. 실제 대상은 LLM(understand)이 정한다. 한국어 단위(개·년·월·일·시·분·초·회·정)는 수가
  그 단위로 **끝날 때만**(뒤에 조사·공백·문장 끝) 뺀다 — `851 분말`·`851 일탈`·`851 정제`의 851은 후보다.
- 제조지시 수량·하한·부족분·작업 시각·설비·주성분 로트는 분석 변수가 아니라 배치 기본 정보(`get_focus_batch`)다.
  지표로 읽혀도 `unknown_metric`으로 알리지 않는다 (`targets.FOCUS_FIELDS`) — 알리면 답이 '기록 없음'이 된다.
- **사건 질문** — 서비스가 최근 사건 20건(발생 일시 최신순, 상태 무관, `IncidentRepository.list_cases` → `chat_service.case_view`)을
  턴마다 `past_cases`로 넣는다. 서술 칸은 `CASE_TEXT_CHARS`로 자른다.
  - `history`(지난 사건의 원인·조치: '저번에 수율이 떨어졌을 때 원인이 뭐였어?', '717 때 원인'): 배치 데이터 없이 사건 툴로 답한다.
    배치를 쓰지 않았으면(`past_only`) '저번' = **종결된** 가장 최근 사건이다. 진행 중인 사건은 RCA가 승인됐어도 답하지 않고,
    보던 배치(focus)의 사건도 뺀다(`case_exclude`). 되묻지 않는다. 결정적 규칙이라 LLM이 진행 중인 배치나 보던 배치의 제품 코드를
    넘겨도 지켜진다(그 제품에 종결된 사건이 없으면 다른 제품의 사건 — `other_product`). 이때 툴은 `get_past_cases`와 문서 검색만
    붙인다(`PAST_ONLY_TOOLS`). focus·관심 배치는 바꾸지 않는다. 이번 사건과 견주는 질문은 `report`다.
  - `similar`(원인이 비슷한 다른 배치의 사건: '851과 비슷한 배치가 이전에 있었나?', '유사 사례 있어?', 이슈 #75): 질문의 배치는
    찾을 사건이 아니라 **기준 배치**(없으면 보던 배치)이고 `case_exclude`로 넘긴다. 사건 툴과 배치 툴을 함께 쓴다.
    - 겹침은 LLM이 아니라 `case_tools.similar_cases`가 정한다: 사건의 `factors`(RCA 조사 데이터 중 채택 원인 R*과 연결된 변수,
      `chat_service.case_view`)가 겹친 수 → 최신 순. 851(자재)과 717(방법)처럼 같은 현상도 6M이 다르게 붙어 6M으로는 찾지 않는다.
    - 기준 배치가 없어도 지목한 원인 지표가 있으면 되묻지 않고 그 지표로 찾는다. 둘 다 없으면 `history`로 답한다.
    - 보던 배치가 있으면 유지, 없으면 기준 배치가 보던 배치가 된다.
    - 답변 규칙은 `prompts.INTENT_ANSWER_RULES["similar"]`: 있다/없다 먼저, 다른 제품·RCA 초안임을 밝힘, 같은 제품 배치 값만 보고
      '비슷한 배치가 없다'고 하지 않음.
  - `report`(이번 사건의 진행·결과: 'RCA 결과는?', '조치 다 끝났어?', '유효성 평가 결과는?', '내가 처리할 보고서 있어?'):
    질문의 배치 → 없으면 보던 배치. 배치 데이터가 없어도 되묻지 않는다. 승인 전 RCA·유효성 평가는 `초안(승인 전)`으로
    넘기고 답도 확정처럼 쓰지 않는다 (`rca_result`, `effectiveness_review.result`).
- **역할** — 라우터가 로그인 프로필(`CurrentProfileDep`)을 넘기고, 서비스는 역할(`people.role`)만 `asker_role`로 그래프에 넣는다
  (이름·로그인 ID는 LLM에 보내지 않는다). 내 처리 대기(`chat_service.my_tasks`) = `list_assigned` 중 `wf.SUMMARY_CARDS`의 내 역할
  상태이고 `wf.is_assignee`인 사건 (보고서 관리 카드와 같은 기준). 다룰 수 있는 데이터는 역할과 무관하게 같다.

### 데이터 상태 구별 — `ChatIssue.kind`
| kind | 상황 |
|---|---|
| `batch_not_found` | DB에 없는 배치 |
| `batch_out_of_scope` | 있지만 분석 범위 밖 (공정 기록 없음, 한 번에 다룰 제품·공정 수 초과) |
| `batch_unchecked` | 질문에서 배치 번호로 인식하지 못해 DB를 확인하지 않은 배치 → 번호를 정확히 적어 달라고 한다 |
| `missing_value` | 배치는 있지만 그 측정값 기록이 없음 — 값은 `null`, **0으로 계산하지 않는다** |
| `unknown_metric` | 분석 데이터에 없는 지표 |
| `no_documents` | 문헌 검색(규정·SOP) 결과 없음 (`no_results`). `tool`로 어느 검색인지 구별 |
| `tool_failed` | 검색 저장소 장애, 예상 못한 툴 예외 (`ToolNode(handle_tool_errors=tool_error_message)` → `[tool_failed]`) |
| `no_cases` | 찾는 사건이 없음 — 배치의 사건 기록 없음, 종결된 지난 사건 없음, 원인이 비슷한 사건 없음 (`get_past_cases`·`get_incident_status`·`find_similar_cases`의 `no_results`) |
| `insufficient_evidence` | 원인 질문인데 그 요인 데이터가 없음 (예: 외기 온도. 작업실 온습도·외기 습도는 IPC `ipc_powder_room_*`·`ipc_powder_outdoor_rh`로 있다) → 원인을 확정하지 않는다 |

### API
| Method | Path | 설명 |
|---|---|---|
| POST | `/api/v1/chat/threads` | 대화 만들기 → 201 (`chat_thread` 행, 소유자 = 세션의 person_id) |
| GET | `/api/v1/chat/threads/{thread_id}` | 다시 열기: 요약되지 않은 최근 대화·`session`(focus·관심 배치·summarized)·`answering` |
| POST | `/api/v1/chat/threads/{thread_id}/messages` | 질문 → SSE `status`·`delta` … `done`/`error` |

```
POST …/messages {"message": "..."}
  → ChatService.prepare  [function 스코프 세션] 에이전트 확인(404/503) → 소유 확인(404) → 대화 차지(409)
                          → 세션 읽기 → 배치 적재 → chat_thread 최근 질문 일시·제목 → 턴 태스크 시작 → 세션 종료
  → 턴 태스크            [DB 세션 없음] AgentService.stream_state("chat", durability="exit") → 큐에 ChatStreamEvent
                          → result가 나오면(finalize 직후) done + 스트림 끝 → compact·저장은 그 뒤에 계속
  → ChatService.stream   큐를 읽기만 → api/sse.py: event: <type>\ndata: {"type": <type>, "content": ...}
```
- **턴은 SSE 연결과 분리된 태스크(`ChatTurnRegistry`, `chat_turns`)로 돈다.** `done`을 받고 연결을 닫거나 도중에 떠나도
  턴은 압축·저장까지 끝난다 (`durability="exit"`에서 실행이 취소되면 그 턴 전체가 저장되지 않기 때문). lifespan 종료 시
  `chat_turns.cancel_all()`.
- 한 대화에 질문은 하나씩: 답을 만드는 중이면 409(`ChatThreadBusyError`), 답을 보낸 뒤 압축 중이면 최대 30초 기다렸다 이어간다.
  **워커 프로세스 안에서만 막는다** — 워커가 여럿이면 같은 대화의 동시 질문을 막지 못한다 (스티키 세션 또는 DB 잠금이 필요해지면 추가).
- 소유자가 아니거나 없는 대화는 404 (존재 여부를 드러내지 않는다). 세션의 person_id와 chat_thread.owner_person_id로 확인한다. 소유자가 검증되지 않은 기존 대화는 404다.
- 제목을 주지 않은 대화는 첫 질문 앞 50자가 제목이 된다. 질문마다 `updated_at` 갱신.
- 이벤트: `status` · `delta` 0개 이상 → 마지막에 **`done`(ChatResult + run_id + thread_id) 또는 `error` 한 건**. `[DONE]` 없음.
  `done.session.summarized`는 이번 턴 **전까지** 요약이 있었는지다 (이번 턴의 압축은 done 뒤에 돈다).
- 스트림 중 예외는 `logger.exception` 후 일반 문구의 `error` 한 건으로 끝낸다 (내부 오류 내용은 보내지 않는다).
  done 뒤의 실패(압축 외 저장 실패 등)는 로그만 남는다 — 그 턴은 세션에 남지 않는다.
- 질문이 몇 초~수십 초라 같은 요청에서 SSE로 답한다 (RCA처럼 백그라운드 + 구독으로 나누지 않는다).
- 설정: `CHAT_MAX_TOOL_CALLS`(configurable `chat_max_tool_calls`), `CHAT_MAX_REFERENCE_BATCHES`(비교 기준 배치 수),
  `CHAT_MEMORY_MAX_TOKENS`·`CHAT_MEMORY_KEEP_TURNS`(configurable `chat_memory_max_tokens`·`chat_memory_keep_turns`),
  `KGMP_SEARCH_MIN_SCORE`, `AGENT_MEMORY_BACKEND`(세션을 재시작 뒤에도 유지하려면 `postgres`).

### 테스트
- 그래프: `tests/agents/chat/fake_model.ScriptedChatModel` — `with_structured_output`(plan)·`bind_tools`(툴 턴 대본)·`ainvoke`
  (`GenericFakeChatModel`로 실제 토큰 스트리밍, 요약 호출은 `SUMMARY_SYSTEM`으로 구별해 `summary` 대본). 툴·통계는 실제로 돈다.
  규정 검색은 `get_vector_search_repository`만 monkeypatch. 여러 턴은 `ChatConversation`(InMemorySaver, 같은 thread_id).
  `test_session.py`(지식 질문 끼우기·관심 배치·다른 제품 비교), `test_compaction.py`(요약·삭제·보존·실패),
  `test_history.py`('저번에…' → 종결된 지난 사건만·되묻지 않음·focus 유지, 사건 진행·초안),
  `test_similar.py`(의도 바로잡기·기준 배치·보던 배치 유지·배치 없는 첫 질문), `test_my_tasks.py`(역할별 처리 대기·관점),
  `tests/agents/tools/test_case_tools.py`(최근 종결 사건 선택·진행 중 사건·원인 변수가 겹치는 사건).
- 턴 실행: `tests/test_chat_turns.py` — done이 압축 전에 나가고 연결을 닫아도 턴이 저장됨, 실패한 턴은 세션 불변·다음 턴 정상,
  압축 중 질문은 기다림, 답하는 중 409.
- API: `tests/db/test_chat.py` — 대본 그래프(registry override)로 SSE 순서·`done`/`error` 종료·스트림 중 열린 트랜잭션 0,
  대화 소유(404)·409·제목, 실제 Chat 그래프 + 대본 LLM으로 seed 값·차이·없는 배치·누락값·후속 질문·다시 열기,
  Postgres checkpointer로 풀·그래프를 새로 만들어도(재시작) 이어지는 대화.
  `_ask`는 SSE 뒤 `chat_turns.wait(thread_id)`로 저장까지 기다린다.
  `tests/db/test_chat_seed.py` — dump.sql + 시연 851 적재 상태에서 '저번' 사건이 717(발생일·수율·근본원인·조치, 851은 RCA가 승인돼도 종결 전까지 제외),
  717·851의 진행 상황 값, 공정 엔지니어·품질 담당자의 처리 대기가 다름.
- 시연 흐름 질문 평가(실제 LLM): `scripts/demo_scenario.py --chat` — 단계(851 적재 → RCA → 발송 → CAPA 진행 → 평가 초안 → 종결)마다
  두 역할의 질문(`scripts/chat_scenario.py`, 이슈 #54 표, 비슷한 사건은 #75)을 `--chat-runs`(3)번씩 새 대화로 묻고 필수 말·내부 용어·출처로
  PASS/FAIL, TTFT·완료 P95를 출력한다. 프롬프트를 바꾼 뒤 돌려 비교한다.

## Notifications (알림) — `app/services/notification_service.py`, `app/api/v1/notifications.py`

수율 일탈·이상 추세 알림의 공통 모듈 (화면 1 수율 일탈 알림 창, 2 알림 센터, 종 배지). 보고서 진행 알림 7종도 여기에 붙였다.
진행 알림은 `yield_detail`이 null이고 제목·요약은 `build_report_text`가 만든다. 같은 사건에 다시 보내도 dedup 키로 1건.

### 흐름
```
수율 감지 모듈 ─ POST /api/v1/notifications/yield-events  (또는 NotificationService.notify_yield_event)
   {notification_type: 수율 일탈|수율 이상, order_id, step_no, yield_pct, yield_lower_limit?, detected_at?, recipient_ids?}
   → [tx] mo_step·수신자 확인(없으면 422) → 수신자별 INSERT … ON CONFLICT DO NOTHING (notification_dedup_key) → 커밋
GET  /notifications          최신순 목록 + unread_count (종 배지)
GET  /notifications/unread-count
POST /notifications/{id}/read   read_at 최초 1번 (다른 수신자·없는 알림 404)
GET  /notifications/events      SSE (DB 폴링, Last-Event-ID → after_id → 연결 후 새 알림)
```
| 규칙 | 내용 |
|---|---|
| 생성 | 수율 알림(`수율 일탈`·`수율 이상`)은 **수율 감지 결과로만** 만든다. 수신자는 감지 모듈이 정하고(`recipient_ids`), 생략하면 그 배치의 담당 공정 엔지니어·품질 담당자(`manufacturing_order.engineer_id`·`qa_id`, 엔지니어가 없으면 422)다. 진행 알림은 7종 — **Agent 작업 완료 → 공정 엔지니어·품질 담당자**: `RCA 완료`(`RcaService`, RCA 보고서를 다 씀), `CAPA 완료`(`CapaAgentService._finalize`, capa_plan 확정), `유효성 평가`(`CapaAgentService._draft_evaluation`, 평가 초안). **품질 담당자 승인 → 공정 엔지니어만**: `RCA 승인`(`RcaReportService.approve`), `CAPA 승인`(`CapaService.approve`), `CAPA 보고서 승인`(`CapaService.approve_report`), `완료보고서 승인`(`CompletionService.approve`). 상태 변경과 같은 트랜잭션에서 만들어 실패(403·409·422)하면 알림도 없다. `RCA 보고서`·`CAPA 보고서`·`CAPA 수행 완료`·`완료 보고서`는 더 만들지 않고 저장된 행을 읽기 위해 유형만 남긴다. 모두 `notify_report`, 응답 `target.report`가 열 보고서. 그 밖의 서비스(재실행 포함)는 알림을 만들거나 지우지 않는다 |
| 중복 | `notification_dedup_key` = (수신자, 배치, 공정, 유형) UNIQUE NULLS NOT DISTINCT. 같은 감지 결과 재전송·RCA 재실행 → 건수·읽음 그대로. 이상 추세 → 수율 일탈은 2건 |
| 스냅샷 | `step_no`·`yield_pct`·`yield_lower_limit`는 **감지 당시 값**. 하한을 생략하면 mo_step 하한. 공정 이름·배치 번호는 조인 |
| 부족분 | `yield_detail.shortfall` = 적용 하한 − 실제 수율 (Decimal, 단위 `%p`). 하한에 못 미친 수율 일탈만, 이상 추세·상한 초과는 null |
| 읽음 | 배지 = `read_at IS NULL` 건수. 지금 확인하기·수율 대시보드에서 보기 → `POST …/read`. 나중에 보기·X는 호출 없음. `dismissed_at`은 쓰지 않는다 |
| 화면 이름 | 저장값 `수율 이상` → `type_label` `이상 추세` (`TYPE_LABELS`). 제목·요약은 생성 시 서버가 만든다 (`build_text`). 알림 센터는 `title`(`수율 일탈, Batch 851`), 알림 창은 `popup_title`(`Batch 851 수율 일탈`, 조회할 때 만든다) |
| 사건 연결 | `target.incident_id` = 그 배치·공정의 사건 (유형이 같은 것 먼저, 최신 1건). 사건이 알림보다 늦게 생기면 그 전에는 null. (배치, 공정)에 UNIQUE가 없어 **JOIN하지 않고** 서브쿼리로 읽는다 |
| 페이지 | `GET /notifications?before_id=` + 응답 `next_before_id`(끝이면 null). 보는 동안 새 알림이 와도 밀리지 않게 offset을 쓰지 않는다 |
| 수신자 | 개인 알림은 로그인 세션의 people.person_id를 사용한다 |

### 실시간 (SSE)
- RCA 진행 SSE와 같은 원칙: **DB에 커밋된 알림만** 보낸다. `NOTIFICATION_POLL_SECONDS`마다 짧은 트랜잭션으로
  `notification_id > 커서`를 읽는다. 워커 메모리로 밀어 주지 않으므로 워커가 여럿이어도 같은 결과다.
- 형식: `retry: 3000` → `id: <notification_id>` / `event: notification` / `data: NotificationStreamEvent`(알림 + unread_count).
  새 알림이 없으면 15초마다 `: ping`, 600초 후 닫힘 → EventSource가 `Last-Event-ID`로 재연결하면 끊긴 동안 만든 알림부터.
- 시작 커서가 없으면 연결 시점의 최신 ID부터 (그 전 알림은 목록 API). 팝업·목록·SSE의 `notification_id`는 같다.
- 한계: 커서가 ID 순서라, 같은 수신자의 알림 두 건이 동시에 다른 트랜잭션으로 커밋되며 ID 순서와 커밋 순서가 뒤바뀌면
  SSE가 앞 ID를 건너뛸 수 있다 (목록에는 있다). 감지가 동시에 몰리는 구조가 되면 LISTEN/NOTIFY나 created 커서로 바꾼다.
- 읽음 변경(다른 탭에서 읽음)은 SSE로 보내지 않는다. 배지는 목록·`unread-count`·다음 이벤트의 `unread_count`로 맞춘다.

### 테스트
- `tests/test_notification_text.py` — 제목·요약, 부족분 1.178%p, 이상 추세 부족분 null, `sse.event(..., id=)`.
- `tests/db/test_notifications.py` — 이슈 완료 조건 4개 + 다른 수신자 404·잘못된 입력 422. SSE는 `service.watch` 직접 소비.
- `tests/db/test_rca.py::test_rca_rerun_keeps_edited_fields` — 1·2차 RCA 뒤에도 알림 2건·read_at 그대로.
- `tests/db/test_completion.py::test_full_lifecycle`·`test_demo.py` — 종결까지 공정 엔지니어 8건·품질 담당자 4건의 순서(`report_seed.ENGINEER_ALERTS`·`QA_ALERTS`), SSE 도착, 재분석·승인 재요청에도 그대로.

## Reports (보고서 관리) — `app/services/report_workflow.py`, `app/services/report_access.py`

배치(사건, `incident_report`) 하나에 발생·RCA·CAPA·유효성 평가·완료 보고서가 1:1로 붙는다. 화면: 수율 대시보드 단계 표시,
보고서 관리 목록·카드, 보고서 5종 상세·편집·승인, 조치 이행 기록. 보완 요청·검토 의견·CAPA 초안 생성은 범위 밖.

### 상태 전이 (`incident_report.status` 하나로 관리)
| 동작 | API | 누가 (역할 + 배치 담당자) | 상태 | 부수 효과 |
|---|---|---|---|---|
| 발생보고서 승인 | `POST /incidents/{id}/approve` (202) | 공정 엔지니어 (`engineer_id`) | `발생보고서 작성 중`·`확인 중` → `RCA 진행 중` | 승인자·승인 일시. **커밋 뒤** `RcaService.start` (실패는 `rca_error`) |
| RCA 다시 시작 | `POST /incidents/{id}/approve` 재호출 (202) | 공정 엔지니어 | `RCA 진행 중` 그대로 | RCA가 실패·취소됐거나 시작되지 않은 사건. 승인 기록은 유지. 실행 중이면 409 `rca_running` |
| (RCA 끝남) | — | — | → `RCA 보고서 작성 중` | 기존 RCA 실행 |
| RCA 발송 | `POST /rca/{id}/report/submit` | 공정 엔지니어 | → `RCA 보고서 검토 중` | `ended_at` |
| RCA 승인 | `POST /rca/{id}/report/approve` | 품질 담당자 (`qa_id`) | → `CAPA 보고서 작성 중` | `RCA 승인` 알림(공정 엔지니어). **커밋 뒤** CAPA Agent 시작, 끝나면 `CAPA 완료` 알림 (CAPA 보고서가 생기기 전에는 CAPA API 404) |
| CAPA 작성 완료 | `POST /capa/{id}/approve` | 품질 담당자 | → `CAPA 진행 중` | `capa_plan.approver_id`·`approved_date`, `CAPA 승인` 알림(공정 엔지니어) |
| (조치 수행) | 시연: `POST /demo/capa/{incident_id}/actions` (CA·PA 한 번에, 852가 없으면 적재) | 현장 (DB에 `actual_done_date`) | `CAPA 진행 중` 그대로 | 모든 조치에 수행 기록 → CAPA Agent가 `capa_action.status = '완료'` → 유효성 평가 초안 + `유효성 평가` 알림(공정 엔지니어·품질 담당자) |
| 유효성 평가 승인 | `POST /capa/{id}/effectiveness/approve` | 품질 담당자 | → `완료보고서 작성 중` | `capa_effectiveness_review` 검토자·승인 일시, `completion_report` 초안 (`CR-` + 사건 번호) |
| CAPA 보고서 승인 | `POST /capa/{id}/report/approve` | 품질 담당자 | `완료보고서 작성 중` 그대로 | `capa_plan.report_approver_id`·`report_approved_at`, `CAPA 보고서 승인` 알림(공정 엔지니어). 다시 요청하면 409 |
| 완료보고서 작성 완료 | `POST /completion/{id}/approve` | 품질 담당자 | → `완료` (종결) | CAPA 보고서 승인 전이면 409 `capa_report_pending`. QA 승인자·승인 일시, `완료보고서 승인` 알림(공정 엔지니어). 이후 모든 보고서 읽기 전용 |

- 규칙의 정본은 `report_workflow.EDIT_STEPS`·`APPROVE_STEPS`(역할·가능 상태·다음 상태), `SUMMARY_CARDS`(역할별 처리 대기 카드)다.
  schema.sql CHECK의 상태 나열 순서와 진행 순서(`LIFECYCLE`)는 CAPA 두 상태가 다르다.
- 역할 문자열은 `people.role`의 `'공정 엔지니어'`·`'품질 담당자'` (`ROLE_ENGINEER`·`ROLE_QA`).
  **역할만으로는 안 된다** — 그 배치의 담당자(`incident_report.engineer_id`/`qa_id`)여야 한다. 담당자가 NULL이면 아무도 못 한다(403).
  배치 담당자는 제조지시(`manufacturing_order.engineer_id`/`qa_id`)에 있고, 발생보고서를 만드는 쪽(수율 감지, 시연 데이터)이 사건으로 복사한다.
- 목록(`GET /incidents`)은 내가 담당자인 사건만 보인다. 조회(GET)는 로그인만, 저장·승인은 역할 + 담당자.
- **화면 상태 7개**: 목록 응답·필터의 `display_status`는 저장된 상태 9개를 묶은 값이다 (`wf.DISPLAY_STATUSES`, `wf.display_status`).
  저장하지 않고 조회할 때 만들며, 권한·전이는 `status`로만 판단한다. `RCA 보고서 검토 중`처럼 이름이 같아도 범위가 다르다
  (화면 상태는 `RCA 보고서 작성 중`도 포함). 진행 순서는 `CAPA 보고서 검토 중` → `CAPA 진행 중`.

### 목록 변경 구독 (SSE) — `app/services/incident_watch_service.py`
- `GET /incidents/events`: 연결 직후(재연결 포함) 1번, 이후 내 목록이 바뀔 때마다 내용 없는 `incidents` 이벤트. 화면은 받을 때마다
  `GET /incidents`·`/incidents/summary`를 다시 조회한다. 목록은 필터·정렬·페이지에 따라 달라 이벤트에 행을 싣지 않는다.
- `INCIDENT_POLL_SECONDS`마다 짧은 트랜잭션으로 내 사건의 목록 행 전부(`IncidentRepository.list_assigned`)를 읽어 이전과 비교한다.
  `updated_at`만 보면 RCA 실패(실행 상태만 바뀜)와 사건 삭제를 놓친다. 목록에 보이는 값을 늘리면 `_rows()`에 넣는다.
- 비교 기준은 첫 이벤트 **전에** 읽는다. 나중에 읽으면 화면이 목록을 조회한 뒤 기준을 읽기 전의 변경이 빠진다.
- ping·10분 제한은 `background.watch_snapshots`를 RCA 진행 SSE와 같이 쓴다. `[DONE]`은 없다.

### 저장·승인 규칙
- **최신본 하나**: 보고서는 사건마다 1행이고 저장은 그 행을 덮어쓴다 (이력 없음). 응답의 `updated_at` = `incident_report.updated_at`
  (사건의 최근 갱신 일시, 목록과 같은 값)은 **표시용**이다. 저장할 때마다 `update_incident(...)`가 올린다 — RCA·CAPA·완료
  보고서처럼 다른 표만 바뀌어도 빈 `values`로 부른다.
- **요청에 version을 받지 않는다.** 단계마다 편집·승인할 수 있는 사람이 담당자 1명뿐이고 중복 승인·지난 단계 편집은 상태 검사가
  막으므로, 클라이언트가 값을 들고 다니게 하지 않는다. 승인·발송은 body가 없다 (`test_requests_do_not_take_version`이 검사).
  같은 사람이 두 화면에서 같은 칸을 고치면 나중 저장이 남는다. 여러 사람이 한 보고서를 편집하게 되면 동시 편집 방지를 다시 넣는다.
- **공용 진입점** `report_access.lock_for(repo, incident_id, profile, step, what)`: `FOR UPDATE` 잠금 →
  없음 404 → 역할·담당자 403 → 상태 409 순서로 검사한다. 저장·승인 서비스는 모두 이것으로 시작한다.
- **부분 저장**: 저장은 `PATCH`. 요청의 `model_fields_set` 중 **값이 바뀐 칸만** 쓴다. 바뀐 칸이 없으면 `updated_at`도 그대로.
  요청 모델은 `ReportUpdate`(datetime을 KST로 바꾸고 tz 제거)를 상속한다. NOT NULL 칸에 null → 422.
- **필수 칸**: 승인·발송·작성 완료 전에 `wf.missing(...)`으로 확인 → `ReportIncompleteError` → 422 + body `missing_fields`.
  상세 응답에도 `missing_fields`·`can_edit`·`can_approve`가 있어 화면이 버튼을 미리 막는다.
- **트랜잭션**: 보고서 서비스는 `Database.transaction()`으로 호출마다 짧게 커밋한다 (목록 `IncidentService`만 요청 세션).
  발생보고서 승인은 커밋한 뒤 `RcaService.start`를 부른다 — 같은 트랜잭션이면 `start`의 incident `FOR UPDATE`와 교착한다.
- **RCA 실패**: 사건 상태는 `RCA 진행 중`에 두고 승인을 되돌리지 않는다 (승인 기록과 상태가 어긋나고 승인된 보고서가 다시 편집된다).
  화면에는 최신 `rca_agent_run.status`로 `RCA 분석 실패`와 `can_approve=true`를 보여 준다. 서버는 자동 재시도하지 않는다.
- **RCA 보고서 편집**: 서술 칸(`REPORT_FIELDS`)과 `root_cause:{n}:cause_desc`만. 고친 칸은 `rca_report_field_edit`에 남고
  (`state = edited`) RCA를 다시 분석해도 덮어쓰지 않는다. 가설·5 Why·채택 근거는 `locked` (편집 시 422). RCA 실행 중이면 409.
- **조치 ID**: `CA-R{n}-01`(시정)·`PA-R{n}-01`(예방) — 원인 1개당 유형별 1건 (`wf.action_code`).
- **유효성 평가**: 조치가 모두 끝나면 CAPA Agent가 근거 요약·종합 판정 초안을 쓰고, 평가 의견은 품질 담당자가 쓴다.
  저장은 `CAPA 진행 중`이면 언제나, 승인은 모든 조치 완료(409 `capa_actions_pending`) → Agent 작성 중 아님(409 `capa_running`) →
  평가 의견·종합 판정(422) 순서로 검사한다. 응답 `actions_done`·`pending_actions`·`capa_running`으로 버튼을 미리 막는다.
  자동 시작이 실패하면 `POST /capa/{id}`. 지표 카드는 채택 원인(R*)과 연결된 `rca_data_source` 변수를
  `InvestigationContext`(평가 배치 포함)에서 일탈 배치 값 → 조치 후 배치 값으로 보여 준다. 합격기준 충족(`met`)은 자동 판정하지 않는다(null).
- 응답의 `documents`(보고서 5종 상태 문구·문서 번호)는 `wf.report_documents(row)` 하나로 만든다.
- **CAPA 분석 화면 값**(`GET /capa/{id}`, 같은 응답을 돌려주는 PATCH·승인 포함): 모두 CAPA Agent의 **승인된 버전**에서 읽는다
  (`CapaRepository.approved_revisions` — 승인 행은 버전 번호만 있고 내용은 같은 버전의 검토 대기 행에 있다).
  - 도출 이유 `sections.plan.actions[].rationale`: 승인된 '초안'의 rationale. 이력이 없으면 null.
  - 문서 근거 `document_evidence`: 승인된 '초안'·'평가 계획'이 인용한 구절(유효성 평가 근거 제외). 청크마다 1건으로 인용 조치를
    모으고 SOP → KGMP 순(`capa_service.document_evidence`). 출처를 저장하기 전 근거는 청크 ID 접두사(`SOP-`·`KGMP-`)로 출처를
    정하고 발췌는 null. 한 조치라도 직접 인용했으면 `reference`(참고 사례)가 아니다.
  - 유사 사례 `similar_cases`: 이 사건을 뺀 **종결('완료') 사건** 중 CAPA 조치가 있는 것(최근 20건에서). 근본원인 6M이 많이
    겹치는 사건 먼저, 같으면 최신 순, 최대 5건 (`capa_service.rank_similar_cases`). 제품은 달라도 된다. CA·PA마다 조치 내용·
    적용 범위·도출 이유(그 사건의 승인된 '초안'). 시연 데이터의 717 도출 이유는 `dump.sql`의 초안 검토 이력이다.
- 오류: `PermissionDeniedError` 403, `ReportNotFoundError` 404, `ReportConflictError` 409, `ReportIncompleteError`·`ReportInputError` 422.
  Swagger 오류 응답은 `app/api/report_docs.py`의 `responses(READ)` / `responses(WRITE)`로 붙인다.
- 로그: 고정 메시지 + `incident_id`·`status`·`fields`(칸 수)만. 보고서 본문은 남기지 않는다.

### 테스트
- `tests/test_report_workflow.py` — 전이·역할·담당자·문서 상태 문구, 요청에 version 없음 (DB 불필요).
- `tests/db/report_seed.py` — 담당 엔지니어(11)·다른 엔지니어(12)·QA(21)·다른 QA(22), RCA·CAPA·평가 배치 시드.
- `tests/db/test_{incidents,incident_report,rca_report,capa_report,effectiveness,completion}.py` — 보고서마다 404·403·409(상태·중복 승인)·422.
- `tests/db/test_incident_events.py` — 목록 변경 SSE. `service.watch` 직접 소비.
- `tests/db/test_completion.py::test_full_lifecycle` — 수율 일탈 → 발생 승인 → RCA(대본 그래프) → 발송 → 승인 → CAPA(대본 LLM) → 유효성 평가 → CAPA 보고서 승인 → 종결, 단계마다 알림.

## Demo (라이브 시연) — `app/services/demo_service.py`, `app/api/v1/demo.py`

`POST /demo/batches/{batch_no}`가 시연 배치(851·852)를 넣고 `DELETE`가 파생 데이터까지 지운다. 로그인 필요, `APP_ENV`가
local·dev일 때만 라우터를 등록한다 (`app/main.py`).

- **예정 배치**: 851~861은 `dump.sql`이 운영 중 캠페인 920013에 제조지시·공정 기준만 넣어 둔 예정 배치다. 적재 여부는 제조지시가
  아니라 **배치 기록(`batch_record`)이 있는지**로 판단한다(`_loaded_order`). 적재는 예정 제조지시를 채우고(`order_id`·캠페인 그대로,
  지시일은 dump.sql 값, 배치 크기·하한은 CSV, 상한은 850), 삭제는 `keep=PLANNED_TABLES`(제조지시·공정 기준)만 남기고 지워 다시 예정으로 되돌린다
  → 수율 대시보드의 캠페인은 시연 API를 몇 번 불러도 12배치 그대로다. 851·852 예정 제조지시의 값은 `dump.sql`이 같은 CSV에서
  API와 같은 규칙으로 계산한다 (적재·삭제 뒤 전체 행이 같다 — `test_load_and_delete_repeatedly`).
- **적재 시각**: 시연 API는 기록의 **모든 일시**(타정 시작·종료, 제조완료일, 관측·IPC 시각, 칭량·혼합, 발생 시각, 초안 문구)를
  적재 시각 기준으로 옮긴다 — 타정 종료 = 적재 시각(분 단위), 간격과 값은 CSV 그대로 (`demo_source.shift_trace`).
  같은 타정기라 타정 시작이 앞 배치(`PREVIOUS_BATCH`)의 타정 종료보다 이르면 앞 배치 종료 1분 뒤에 시작하게 민다
  (851 바로 뒤에 852를 적재하면 852 종료가 지금보다 늦다). 비교시험(`powder_trial_*`)은 원래 일탈 다음 날 시험이라
  시:분은 그대로 두고 적재 시각 이전 날짜로 옮긴다. 예정 제조지시의 지시일은 바꾸지 않는다 (`test_load_stamps_load_time`).

- **값의 정본은 `data/dump.sql`과 같은 CSV**다. `dump.sql`의 배치 기록 규칙을 바꾸면 `demo_source.py`·`demo_service.py`도 같이 바꾼다
  (`test_api_and_dump_sql_make_the_same_records`가 어긋남을 잡는다). 제품·담당자·설비·로트·공정은 배치 850에서 복사한다.
- **CSV의 값은 버리지 않는다.** 숫자 칸이 없는 열도 IPC 상세(`br_ipc_result.result_text`)에 CSV 행 전체로 남긴다
  (`test_every_csv_value_is_stored`, 시연 API가 넣은 행은 일시 열만 적재 시각 기준으로 옮긴 값). 셋업·정지 값은 60행(10분) 이상 이어진 첫 가동 구간을 본생산 시작으로 보고 계산한다.
- **한 트랜잭션**: 배치 기록 → 수율 판정(`judge`, 하한·상한) → 벗어나면 발생보고서 초안 → 알림(`notify_yield`). 초안을 알림보다 먼저
  만들어 첫 SSE부터 `target.incident_id`가 있다. 초안은 5개 구역을 모두 채우고, 원인이나 현장 확인 사실을 지어내지 않는다.
- **삭제**: 사건을 `FOR UPDATE`로 잠그고 `manufacturing_order`에서 FK로 이어지는 모든 표를 자식부터 지운다 (표 목록을 코드에 적지 않는다,
  제조지시·공정 기준은 남긴다).
  커밋 뒤 이 워커의 RCA·CAPA 실행을 취소한다. 다른 워커의 실행은 결과 저장 때 사건이 없어 버려진다. 851을 지우면 852도 지운다.
- **조치 수행**: `POST /demo/capa/{incident_id}/actions`가 그 사건의 남은 조치 전부(CA·PA 구분 없음)에 수행일·증빙·`완료`를 쓰고,
  조치 후 배치(`NEXT_BATCH` — 851 사건이면 852)가 아직 예정이면 **같은 트랜잭션에서 적재**한다(응답 `loaded_batch`, 이미 있으면 null).
  시연 순서가 '조치 수행 → 조치 후 배치 생산 → 유효성 평가'가 되게 하기 위해서다. 잠금은 시연 잠금(`DemoRepository.lock`) → 사건 순서
  (`delete`와 같다). 커밋한 뒤 `CapaAgentService.start_evaluation`을 부른다 (같은 트랜잭션이면 사건 잠금을 기다려 교착).
  평가는 그 852를 조치 후 배치로 본다. 평가 초안이 끝나면
  공정 엔지니어·품질 담당자에게 `유효성 평가` 알림(화면 `조치 수행·유효성 평가 완료` — 조치 수행과 평가 완료를 한 알림으로)이 간다.
  - **배치가 아니라 사건 단위**다. 조치는 CAPA 보고서(사건마다 1개)에 딸리고, 한 배치에 사건이 여럿일 수 있다
    ((배치, 공정) UNIQUE 없음). 다른 보고서 API(`/capa/{incident_id}/…`)와 같이 사건 ID로 대상을 정한다.
  - 검사: 사건 없음·시연 배치(851·852)의 사건이 아님 404 → 그 배치의 공정 엔지니어·품질 담당자가 아님 403
    (현장 대신 누르는 버튼이라 역할은 묻지 않음) → CAPA 보고서 없음 404 → `CAPA 진행 중`이 아님·이미 수행 409.
- 배포 이미지에는 `data/csv/13_powder_trace.csv`만 들어간다 (`Dockerfile`, `.dockerignore`).
- **전체 시연 검증 (배치 프로그램)**: `DEMO_PRO_PASSWORD=… DEMO_QA_PASSWORD=… uv run python scripts/demo_scenario.py` — 실행 중인 로컬 서버에
  851 적재부터 종결까지 API로 실행(실제 LLM)하고 응답을 `scripts/out/<시각>/`에 남긴 뒤 프롬프트 목표(유보 문구·비교시험 값 인용·
  조치 수행의 852 적재·유효성 판정·알림 수)를 PASS/FAIL로 출력한다. 852는 따로 적재하지 않는다 (조치 수행이 적재).
  프롬프트를 바꾼 뒤 다시 돌려 비교한다. `--chat`을 주면 단계마다 챗봇 질문도 평가한다 (Chat Agent "테스트").
  사용법·종료 코드는 README "시연 시나리오 스크립트 (배치 프로그램)".

## SSE — `app/api/sse.py`

SSE는 HTTP 표현 형식이라 **api 레이어에서만** 만든다. 레이어마다 공용 지점이 따로 있다.

| 레이어 | 공용 지점 | 하는 일 |
|---|---|---|
| agents | `app/agents/progress.py` | `emit_step`(진행)·`emit_answer`(결정적 답 조각) custom 이벤트, `SKIP_STREAM_TAG`(답이 아닌 LLM 호출). SSE를 모른다 |
| services | 이벤트 스키마 (`ChatStreamEvent`, `RcaProgressEvent`, `NotificationStreamEvent`, `IncidentListEvent`, `StreamEvent`) | Pydantic 이벤트만 내보낸다. SSE 문자열·헤더·`fastapi`를 import하지 않는다 |
| api | `app/api/sse.py` | `sse.data(...)`·`sse.event(name, ..., id=)`·`retry()`·`PING`·`DONE`·`sse_response(lines)`(헤더 포함)·`response_doc(...)` |

- 라우터끼리 SSE 도우미를 import하지 않는다 (`from app.api.v1.rca import _progress_sse` ✗). 공용은 `app.api.sse`에 둔다.
- 헤더 `Cache-Control: no-cache`, `X-Accel-Buffering: no`는 `sse_response`가 붙인다 (프록시 버퍼링 방지).
- 검증(404/422)은 스트림을 열기 **전에** 끝내 일반 JSON 에러로 응답한다. 스트림이 시작된 뒤의 오류는 각 형식의 error 이벤트로.
- 스트리밍 라우트에서 DB가 필요하면 `FunctionDbSessionDep`(`Depends(get_db_session, scope="function")`)로 받아
  엔드포인트 함수 안에서 적재를 끝낸다. `DbSessionDep`는 응답 전송이 끝난 뒤 정리되므로 스트림 내내 트랜잭션이 열려 있다.

## Logging — `app/core/logging_config.py`, `app/api/middleware.py`

### 구성
- `configure_logging(settings)`가 root 로거 하나에 stdout 핸들러를 붙인다 (`create_app()`과 lifespan에서 호출).
  uvicorn 로그도 같은 포맷으로 나오고, `uvicorn.access`는 끈다 (아래 미들웨어가 대체).
- `LOG_FORMAT=text`(로컬) / `json`(배포·EKS, 한 줄 JSON). `LOG_LEVEL` 기본 `INFO`.
- **log context**: `bind_log_context(**fields)`로 넣은 값이 같은 요청(하위 asyncio 태스크·LangChain executor 포함)의 모든 로그에 자동으로 붙는다.
  - `RequestLoggingMiddleware` → `request_id`
  - `AgentService._prepare` → `agent_id`, `thread_id`, `run_id`

### 요청 로그 — `RequestLoggingMiddleware`
- 순수 ASGI 미들웨어. `X-Request-ID`를 받으면(영숫자·`._-`, ≤128자) 그대로, 없으면 생성해 응답 헤더로 돌려준다 (CORS `expose_headers` 포함).
- 요청 1건당 `app.access` 로그 1줄: `method`, `path`, `status`, `duration_ms`, `client_ip`. SSE는 스트림 종료까지의 시간.
  5xx는 ERROR, 미처리 예외는 traceback 포함. 응답 도중 끊기면 `client_disconnected=true`.
- `/health` 2xx는 기록하지 않는다 (probe 노이즈).
- 쿼리스트링·헤더·body는 기록하지 않는다.

### 에이전트 실행 로그
- 실행 1건당 `agent run finished` 1줄 (`app.services.agent_service`):
  `mode`(invoke/stream), `status`(ok/interrupted/error/cancelled), `model`, `duration_ms`,
  `llm_calls`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `tool_calls`, `tool_errors`, `error_type`
  + context(`request_id`, `agent_id`, `thread_id`, `run_id`).
- 모델 선택 지표 (이슈 #71): `models`(응답의 모델 이름), `tokens_by_model`(모델 → input·output·cached),
  `cost_usd`(단가 `MODEL_PRICING` × 토큰, 반올림 없음 — 단가 없는 모델이 섞이면 null),
  `tasks`(`task:` tag → calls·duration_ms·토큰, tag 없는 호출은 `-`), `structured_errors`(작업 → 구조화 출력 파싱 실패 수).
- `tool_errors`는 예외로 끝난 툴과 `handle_tool_error=True`로 처리된 `ToolException`(결과 `status="error"`)을 모두 센다.
- RCA 5 Why는 가설마다 `five why verified`(INFO) 1줄 — `cited`·`accepted`·`downgraded`(근거 인정률), `confirmed_whys`,
  `verdict`, `category_6m`. CAPA는 기존 `capa draft rejected`. 개수만 남기고 내용은 남기지 않는다.
- 집계는 `AgentRunLogger` 콜백이 한다. 툴은 `tool finished`(DEBUG) / `tool failed`(WARNING)로 **이름과 소요 시간만**.
- **메시지 내용(사용자 입력, LLM 응답, 툴 인자/결과)은 절대 로그에 남기지 않는다.** `tests/test_agent_logging.py`가 검사한다.
- LLM 트레이싱은 아래 "Tracing — LangSmith" 참고. 로그의 `run_id`가 LangSmith 루트 run id와 같다.

### 로그 작성 규칙
```python
logger = logging.getLogger(__name__)

# DO — 고정 메시지 + extra 필드 (JSON에서 필드로 검색 가능)
logger.info("product imported", extra={"product_id": product.product_id, "rows": count})

# DON'T — f-string에 값 섞기, print, 비밀값/개인정보/본문 로깅
logger.info(f"imported {product}")
print("debug", payload)
```
- 예외는 `logger.exception(...)` 또는 `exc_info=True`. 반복 호출되는 경로(probe 등)는 traceback 없이 `error_type`만.
- `extra` 키로 LogRecord 기본 속성 이름(`name`, `msg`, `args`, `message` 등)을 쓰지 않는다 (KeyError).

## Tracing — LangSmith (`app/core/tracing.py`)

### 켜는 법
`.env`(배포는 K8s Secret/env)에 `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY=...`. 나머지는 선택:

| 키 | 기본값 | 설명 |
|---|---|---|
| `LANGSMITH_PROJECT` | `creatorcrew-be-{APP_ENV}` | 환경별 프로젝트 |
| `LANGSMITH_ENDPOINT` | `https://api.smith.langchain.com` | EU·자체 호스팅 시 변경 |
| `LANGSMITH_HIDE_CONTENT` | prod만 `true` | 입력/출력 내용 미전송 (구조·지연·토큰·에러만) |
| `LANGSMITH_SAMPLING_RATE` | `1.0` | 트래픽 많을 때 prod에서 낮춘다 |

- Settings 값으로 `langsmith.Client`를 lifespan에서 1개 만들고(`tracing.configure`), 실행마다 `LangChainTracer`를 붙인다(`tracing.callbacks`).
  종료 시 `tracing.shutdown()`이 남은 트레이스를 전송한다.
- `langchain-teddynote`의 `logging.langsmith()`는 쓰지 않는다 (`os.environ` 3개 설정 + `print`가 전부인데 의존성 44개, JVM 브리지 포함).
- 키 이름은 `LANGSMITH_*`만 쓴다. 구 이름 `LANGCHAIN_TRACING_V2` / `LANGCHAIN_API_KEY`는 읽지 않는다.

### 키 1개로 서비스 사용자(End-User) 구분
서비스 전체가 LangSmith 키 1개, 환경별 프로젝트 1개를 쓴다. 사용자는 **루트 run metadata**로 구분한다.

| 위치 | 값 | LangSmith에서 |
|---|---|---|
| run name | `agent_id` | 트레이스 이름 |
| run id | 우리 `run_id` | 로그의 `run_id`로 트레이스 바로 검색 |
| tags | `agent:{agent_id}`, `env:{APP_ENV}` | 태그 필터 |
| metadata | `user_id`, `user_id_source`, `thread_id`, `request_id`, `agent_id`, `model` | `metadata_key = user_id` 필터 → 사용자별, Threads 뷰 → 대화별 |

- 사용자 결정 우선순위 (`AgentService.resolve_end_user`):
  1. `app/api/deps.py:get_authenticated_user_id()` — 로그인 세션의 person_id를 문자열로 반환한다 → `source="auth"`, body의 `user_id`는 무시
  2. 요청 body `user_id` → `source="client"` (검증 안 된 값)
  3. 없음 → `user_id="anonymous"`. 장기 메모리 네임스페이스(`configurable.user_id`)는 실행마다 `anonymous:{uuid}`로 분리
- `user_id`에는 **내부 식별자만**. 이메일·이름·전화번호 등 개인정보 금지.
- 사용자 ID를 tag로 넣지 않는다 (카디널리티가 커져 tag 목록 오염).
- 같은 `user_id`가 우리 로그(log context)에도 붙어 access 로그·`agent run finished`와 LangSmith를 오갈 수 있다.

### 에이전트 코드에서
- 아무것도 하지 않아도 그래프 노드·LLM·툴 호출이 하위 run으로 잡힌다.
- 그래프 안에서 `LangChainTracer`·`Client`를 직접 만들거나 `@traceable`로 별도 프로젝트에 보내지 않는다 (설정·마스킹 우회).

## Async Routes

### Decision rule

| 라우트가 하는 일                        | 사용         |
|----------------------------------------|-------------|
| `await` 가능한 non-blocking I/O        | `async def` |
| Blocking I/O (async 클라이언트 없음)     | `def` (sync, threadpool에서 실행) |
| 둘 다 섞임                              | `async def` + blocking 부분은 `run_in_threadpool` |
| CPU-bound 작업 (>50 ms)                 | 워커 프로세스로 분리 (Celery / RQ / Arq) |

I/O가 전혀 없는 가벼운 라우트(예: `/health`)는 `async def`로 작성한다.

### Do / Don't

```python
# DON'T — async 라우트 안의 blocking 호출은 이벤트 루프 전체를 멈춘다
@router.get("/bad")
async def bad():
    time.sleep(10)  # 이 워커의 모든 요청이 멈춤
    return {"ok": True}


# DO — sync 라우트는 FastAPI가 threadpool에서 실행
@router.get("/sync-ok")
def sync_ok():
    time.sleep(10)  # threadpool 워커 하나만 점유
    return {"ok": True}


# DO — awaitable sleep을 쓰는 async 라우트
@router.get("/async-ok")
async def async_ok():
    await asyncio.sleep(10)  # 제어권을 넘겨 다른 요청 처리 가능
    return {"ok": True}


# DO — async 라우트에서 sync 라이브러리를 호출해야 할 때
from fastapi.concurrency import run_in_threadpool


@router.get("/wrap")
async def wrap():
    result = await run_in_threadpool(legacy_sync_client.fetch, "id")
    return result
```

### Threadpool 주의
- Starlette 기본 threadpool 크기는 40. 포화되면 모든 sync 라우트가 느려진다.
- 스레드는 코루틴보다 비싸다. 이유 없이 sync 라우트를 쓰지 않는다.

## Pydantic

### 내장 validator 활용
```python
from enum import StrEnum
from pydantic import AnyUrl, BaseModel, EmailStr, Field


class MusicBand(StrEnum):
    AEROSMITH = "AEROSMITH"
    QUEEN = "QUEEN"
    ACDC = "AC/DC"


class UserCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    email: EmailStr  # email-validator 패키지 필요 (uv add "pydantic[email]")
    age: int = Field(ge=18)  # 필수, 18 이상
    favorite_band: MusicBand | None = None
    website: AnyUrl | None = None
```

> **Don't** `Field(ge=18, default=None)`. 제약과 기본값이 모순된다.
> 필수(`Field(ge=18)`)인지 선택(`int | None = Field(default=None, ge=18)`)인지 정한다.

### 공용 base model — `app/schemas/base.py`

응답의 시각은 모두 KST이고 `+09:00`을 붙인다 (예: `2021-01-22T04:13:00+09:00`).

- 시각(`datetime`)이 있는 **응답 모델은 `CustomModel`을 상속**한다. `tests/test_response_time.py`가 빠진 모델을 잡는다.
  LLM 구조화 출력 모델은 상속하지 않는다.
- DB 열은 시간대 없는 `TIMESTAMP`이고 값은 KST다. 앱 연결은 `app/db/session.py`가 세션 시간대를 `Asia/Seoul`로 고정해
  `CURRENT_TIMESTAMP`도 KST로 찍힌다. psql로 직접 넣는 SQL은 `SET LOCAL TIME ZONE 'Asia/Seoul'`을 쓴다 (`data/dump.sql`).
- 입력 시각은 `to_naive_kst()`(`app/core/timezone.py`)로 KST로 바꾼 뒤 시간대를 뗀다. 시간대가 없으면 KST로 본다.
  `replace(tzinfo=None)`으로 떼기만 하면 UTC 입력이 9시간 어긋난다.

## Settings — `app/core/config.py`

설정은 `app/core/config.py`의 **`Settings` 클래스 하나**로 관리한다. 값은 환경변수 / `.env`에서 로드된다.

```python
# app/core/config.py (요약)
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_ENV: Literal["local", "dev", "prod"] = "local"
    POSTGRES_PASSWORD: SecretStr | None = None  # 비밀값은 SecretStr
    ...


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

- 라우터/의존성에서는 `SettingsDep`(`app/api/deps.py`)로 주입받는다. 모듈 import 시점에 `Settings()`를 새로 만들지 않는다.
- 비밀값은 `SecretStr`로 선언하고 `.get_secret_value()`로 꺼낸다. 로그에 출력하지 않는다.
- 새 키를 추가하면 `.env.example`에도 추가한다 (값은 비우거나 예시값).
- 설정이 커지면 **같은 파일 안에서** `env_prefix`를 가진 하위 `BaseSettings`(예: `AuthSettings`, `env_prefix="AUTH_"`)로 분리하고 `get_settings()`와 같은 방식으로 캐시한다.

## Dependencies — `app/api/deps.py`

### Annotated 사용, default-arg `Depends(...)` 금지

```python
# DO — app/api/deps.py
from typing import Annotated
from fastapi import Depends

SettingsDep = Annotated[Settings, Depends(get_settings)]


async def get_health_service(settings: SettingsDep) -> HealthService:
    return HealthService(settings)


HealthServiceDep = Annotated[HealthService, Depends(get_health_service)]


# app/api/health.py
@router.get("/health")
async def health_check(service: HealthServiceDep) -> HealthResponse:
    return service.check()


# Avoid — default-argument 형태 (legacy)
async def health_check(service: HealthService = Depends(get_health_service)): ...
```

### 의존성 안에서 검증까지 (단순 주입 X)
```python
async def valid_post_id(post_id: UUID4, service: PostServiceDep) -> PostResponse:
    post = await service.get_by_id(post_id)
    if not post:
        raise PostNotFound()
    return post
```

### 의존성 체이닝으로 재사용
```python
async def valid_owned_post(
    post: Annotated[PostResponse, Depends(valid_post_id)],
    token_data: Annotated[dict, Depends(parse_jwt_data)],
) -> PostResponse:
    if post.creator_id != token_data["user_id"]:
        raise UserNotOwner()
    return post
```

### 규칙
- 의존성은 **요청 단위로 캐시**된다. 한 요청에서 같은 `Depends(x)`가 여러 번 나와도 `x`는 한 번만 실행.
- `async def` 의존성을 우선한다. sync 의존성은 threadpool에서 실행되어 오버헤드가 생긴다.
  (`get_settings`처럼 `lru_cache`로 감싼 가벼운 함수는 예외)
- 같은 의존성을 공유하려면 경로 변수 이름을 통일한다 (`/profiles/{profile_id}`, `/creators/{profile_id}`).

## Authentication — 세션 로그인

`SessionMiddleware`의 서명 쿠키에는 person_id만 저장한다. 사용자 조회와 Argon2id 비밀번호 검증은
AuthService를 거친다. 채팅·개인 알림·마이페이지는 인증 필수이며 일반 에이전트·RCA는 선택 인증이다.
기존 데이터베이스의 계정 준비와 API 계약은 README의 사용자 인증과 마이페이지를 참고한다.

## Authentication — JWT (도입 예정)

**`PyJWT`** 사용. `python-jose` 금지(유지보수 중단).

```python
import jwt  # PyJWT
from jwt.exceptions import InvalidTokenError


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(
            token, settings.JWT_SECRET.get_secret_value(), algorithms=[settings.JWT_ALG]
        )
    except InvalidTokenError as exc:
        raise InvalidCredentials() from exc
```

## Database — PostgreSQL + SQLAlchemy 2.x async

### 스키마
- **정본은 `data/schema.sql`** (ERDCloud [ERD261123](https://www.erdcloud.com/d/cw6cACeMK35PEp39Z)에서 생성, 테이블 46개).
  ERD 컬럼 코멘트에만 있던 UNIQUE·CHECK·복합 FK(`rca_root_cause → rca_hypothesis`)도 들어 있다.
- ORM(`app/models/`)은 SQL을 **따라간다**. ORM으로 DDL을 만들지 않는다 (`Base.metadata.create_all` 금지).
- `tests/db/test_schema.py`가 실제 PostgreSQL 18에 `schema.sql`을 적용해 ORM과 컬럼·타입·nullable·PK·FK·UNIQUE·CHECK를 비교한다.
- 로컬: `docker compose up -d` → 빈 볼륨일 때 `/docker-entrypoint-initdb.d`로 자동 적용. 재생성은 `docker compose down -v && docker compose up -d`
- RDS: `psql "host=<endpoint> dbname=<db> user=<user> sslmode=require" -v ON_ERROR_STOP=1 -f data/schema.sql` (트랜잭션으로 감싸져 있어 실패 시 전체 롤백)

### 스키마 변경 절차 (Alembic 도입 전)
1. ERDCloud 수정 → 2. `data/schema.sql` 수정 → 3. `app/models/` 수정 → 4. `uv run pytest tests/db` 통과
5. `ALTER` 스크립트는 두지 않는다. DB를 비우고 `schema.sql` → `dump.sql`로 다시 만든다 (RDS 절차는 README "RDS 만들기")

### 연결
- 드라이버: **psycopg v3** 하나만 (`postgresql+psycopg`). LangGraph Postgres checkpointer와 같은 드라이버. `asyncpg` 추가 금지.
- 접속 URL: `settings.database_url` — `POSTGRES_*`로 `sqlalchemy.URL.create` 조립(비밀번호 이스케이프), `sslmode`는 `POSTGRES_SSLMODE`.
  하나라도 비어 있으면 `None` → DB 없이 기동하고 DB 의존 API는 503.
- RDS는 SSL을 강제하므로 `POSTGRES_SSLMODE=require`(또는 RDS CA 번들과 함께 `verify-full`).
- `app/db/session.py`의 `database`(`Database` 홀더)를 `app/main.py` lifespan에서 `connect()` / `disconnect()` 한다.
  engine 생성은 접속하지 않으므로 DB가 꺼져 있어도 서버는 뜬다. 접속 타임아웃 5초.
- 세션은 `DbSessionDep`로 주입한다. **요청 단위 트랜잭션**(`sessionmaker.begin()`): 정상 종료 시 commit, 예외 시 rollback.
  repository/service에서 `commit()`을 호출하지 않는다.
  예외: 요청보다 오래 도는 백그라운드 작업(RCA)은 `database.transaction()`으로 단계마다 짧은 트랜잭션을 연다.
  SSE 등 스트리밍 응답 라우트는 `FunctionDbSessionDep`(`scope="function"`) — 엔드포인트 함수가 끝날 때(스트림 시작 전) 커밋·종료.
- DB 접속 실패(`sqlalchemy.exc.OperationalError`)는 `app/api/errors.py`가 503 `Database unavailable`로 변환한다.
- `/health`는 항상 200이고 `database: ok | unavailable | not_configured`로 DB 상태만 알려준다 (liveness가 DB 장애로 재시작하지 않도록).

```python
# app/api/deps.py — 세션 → repository → service 조립
async def get_product_service(session: DbSessionDep) -> ProductService:
    return ProductService(ProductRepository(session))


# app/repositories/product_repository.py — SQLAlchemy 2.0 스타일
class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, *, limit: int, offset: int) -> list[Product]:
        stmt = select(Product).order_by(Product.product_id).limit(limit).offset(offset)
        return list(await self._session.scalars(stmt))
```

### ORM 모델 규칙
- `Mapped[...]` + `mapped_column`. NOT NULL 여부는 `Mapped[T]` / `Mapped[T | None]`로 표현.
- PK·FK·UNIQUE·CHECK는 `__table_args__`에 `schema.sql`과 **같은 이름**으로 명시.
  단, `CheckConstraint`는 naming convention이 `%(constraint_name)s`를 쓰므로 짧은 이름만 준다
  (`name="source_system"` → `rca_data_source_source_system_check`).
- `relationship()`은 필요한 도메인을 구현할 때 추가한다 (lazy load는 async에서 에러 → `selectinload` 등 명시적 로딩).

### 네이밍 규칙
- `lower_case_snake`
- 테이블명 단수형: `post`, `user`, `post_like`
- 관련 테이블은 prefix로 묶기: `payment_account`, `payment_bill`
- `datetime`은 `_at`, `date`는 `_date` 접미사
- 같은 FK는 모든 테이블에서 같은 컬럼명 사용 (`profile_id`를 어떤 곳은 `user_id`로 쓰지 않기)

### SQL 우선, Pydantic은 그다음
- join, 집계, JSON 형태 가공은 SQL에서 한다 — Postgres가 CPython보다 빠르다.
- Pydantic은 응답 검증용으로만 쓰고, 데이터 변환 도구로 쓰지 않는다.

## Background work — BackgroundTasks vs Celery

| BackgroundTasks를 쓸 때                  | Celery / Arq / RQ를 쓸 때                   |
|------------------------------------------|--------------------------------------------|
| 1초 미만 작업                             | 수 초~수 분 걸리는 작업                      |
| 실패해도 조용히 버려도 됨                  | 재시도, dead-letter, 모니터링 필요           |
| 프로세스 내 작업 (메일 발송, 로그 기록)     | CPU-heavy 또는 별도 풀 필요                  |
| 스케줄링 불필요                           | cron, ETA, rate limit 필요                  |

```python
from fastapi import BackgroundTasks


@router.post("/signup")
async def signup(data: SignupIn, bg: BackgroundTasks, service: UserServiceDep) -> UserResponse:
    user = await service.create_user(data)
    bg.add_task(send_welcome_email, user.email)  # fire-and-forget, 같은 프로세스
    return user
```

> BackgroundTasks는 **응답 전송 후 같은 워커 프로세스에서** 실행된다. 워커가 죽으면 작업도 사라지고
> 재시도도 없다. 장애 알림을 받아야 할 작업에는 쓰지 않는다.

## Testing

### 처음부터 async client 사용
`httpx.AsyncClient` + `ASGITransport` + `@pytest.mark.anyio`.
anyio pytest 플러그인은 FastAPI 의존성으로 이미 설치되어 있으므로 **pytest-asyncio를 추가하지 않는다.**
Starlette `TestClient`는 쓰지 않는다.

```python
# tests/conftest.py
@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


# tests/test_health.py
@pytest.mark.anyio
async def test_health_check(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
```

> **Don't** `async_asgi_testclient` 사용 — 유지보수 중단.

### DB 통합 테스트 — `tests/db/`
DB를 mock하지 않는다. testcontainers로 `postgres:18`을 띄우고 `data/schema.sql`을 적용한다 (세션당 1회, Docker 없으면 skip).
`database` fixture가 `get_database`를 테스트 DB로 override하고, 테스트가 끝나면 모든 테이블을 `TRUNCATE ... RESTART IDENTITY`한다.

```python
async def test_get_product(client: AsyncClient, database: Database) -> None:
    async for session in database.session():
        await session.execute(insert(Product), [{"product_name": "제품 1", ...}])

    response = await client.get("/api/v1/products/1")
    assert response.status_code == 200
```

### 테스트에서 의존성 교체
내부 구현을 monkeypatch하지 않고 FastAPI의 `dependency_overrides`를 쓴다.

```python
from app.core.config import Settings, get_settings
from app.main import app


@pytest.fixture
def _override_settings():
    app.dependency_overrides[get_settings] = lambda: Settings(APP_ENV="dev")
    yield
    app.dependency_overrides.clear()
```

## Migrations — Alembic (도입 예정)

현재는 `data/schema.sql`로 관리하고, 바뀌면 DB를 다시 만든다. Alembic 도입 시 첫 리비전은 `schema.sql`과 동일한 상태를 기준(baseline)으로 `stamp`한다.

- 마이그레이션은 정적이고 되돌릴 수 있어야 한다 (`downgrade` 필수).
- async 템플릿 사용: `uv run alembic init -t async migrations` (레포 루트 `migrations/`)
- `migrations/env.py`의 `target_metadata`는 `app.db.base.Base.metadata`, URL은 `settings.database_url`.
- 파일명은 날짜 + 설명:
  ```ini
  # alembic.ini
  file_template = %%(year)d-%%(month).2d-%%(day).2d_%%(slug)s
  ```
  → `2026-12-01_add_post_content_idx.py`

## API documentation

### 운영 환경에서 docs 숨기기
`app/main.py`에 적용되어 있다. `APP_ENV=prod`이면 `/docs`, `/redoc`, `/openapi.json`이 비활성화된다.

```python
SHOW_DOCS_IN = {"local", "dev"}

app = FastAPI(
    ...,
    openapi_url="/openapi.json" if settings.APP_ENV in SHOW_DOCS_IN else None,
)
```

### 오류 응답 — `app/api/errors.py`, `app/schemas/error.py`
모든 오류 본문은 `ErrorResponse` 모양이다. `detail` 외의 칸은 해당할 때만 붙는다.

| 칸 | 내용 |
|---|---|
| `detail` | 항상 **한국어 문자열**. 화면에 그대로 보여 줄 수 있다 |
| `code` | 같은 상태 코드의 원인 구별. RCA 시작 409: `rca_running`·`rca_locked`·`rca_invalid_status` |
| `errors` | 입력 검증 실패(422)에서 문제가 된 칸 `{loc, type, msg}`. **입력값(`input`·`ctx`)은 넣지 않는다** (비밀번호 노출) |
| `missing_fields` | 승인에 필요한데 빈 보고서 칸 (422) |

- 도메인 예외(`app/core/exceptions.py`)의 메시지가 `detail`이 되므로 한국어로 쓴다. 화면이 문구로 원인을 구별해야 하면 `code`를 준다.
- Swagger 공통 422는 `app/main.py`에서 `ErrorResponse`로 바꿔 적는다 (FastAPI 기본 `HTTPValidationError` 아님).

### 엔드포인트 문서화
```python
from fastapi import APIRouter, status

router = APIRouter(prefix="/items", tags=["items"])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create an item",
    description="Creates an item owned by the authenticated user.",
    responses={
        status.HTTP_400_BAD_REQUEST: {"model": ErrorResponse, "description": "Validation error"},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse, "description": "Slug already exists"},
    },
)
async def create_item(payload: ItemCreate, service: ItemServiceDep) -> ItemResponse: ...
```

## Linting

```shell
uv run ruff check --fix .
uv run ruff format .
```

설정은 `pyproject.toml`의 `[tool.ruff]` (line-length 100, target py312, rules `E,F,I,UP,B`).
커밋 전 위 두 명령과 `uv run pytest`가 통과해야 한다.

---

## Anti-patterns — AI 에이전트가 자주 하는 실수

diff를 리뷰할 때 아래 항목을 확인한다.

| Anti-pattern | 문제 | 해결 |
|---|---|---|
| `async def` 안에서 `requests.get(...)` | 이벤트 루프 블로킹 (`requests`는 sync) | `httpx.AsyncClient` 또는 `await run_in_threadpool(requests.get, ...)` |
| `async def` 안에서 `time.sleep` / `open()` / sync DB 드라이버 | 이벤트 루프 블로킹 | `asyncio.sleep`, `aiofiles`, async 드라이버(psycopg async) |
| 라우터에서 repository·DB 세션·ORM 모델 직접 사용 | 레이어 건너뛰기, 비즈니스 로직이 api에 흩어짐 | `api → services → repositories` 순서로만 호출 |
| services에서 `HTTPException` / `Request` 사용 | 비즈니스 레이어가 HTTP에 묶임 | 도메인 예외를 raise하고 api 레이어(또는 exception handler)에서 HTTP로 변환 |
| `from jose import jwt` | `python-jose` 유지보수 중단 | `import jwt` (PyJWT) |
| `from async_asgi_testclient import TestClient` / Starlette `TestClient` | 유지보수 중단 / 이 프로젝트 표준 아님 | `httpx.AsyncClient` + `ASGITransport` |
| `pytest-asyncio` 추가, `@pytest.mark.asyncio` | anyio 플러그인과 중복 | `@pytest.mark.anyio` |
| 시각이 있는 응답 모델을 `BaseModel`로 선언, 시각을 `strftime`으로 자르기 | 시간대 없는 시각이 나가 화면이 9시간 어긋남 | `app.schemas.base.CustomModel` |
| 입력 검증 오류 응답에 FastAPI 기본 `exc.errors()`를 그대로 노출 | 비밀번호 등 입력값이 응답에 남음 | `app/api/errors.py` 공통 처리 (`loc`·`type`·`msg`만) |
| `model_config = ConfigDict(json_encoders={...})` | Pydantic v2에서 deprecated | `@field_serializer` 또는 `Annotated[T, PlainSerializer(...)]` |
| `Field(ge=18, default=None)` | 제약과 기본값 모순 | 필수/선택 중 하나만 |
| `def get_user(id: int = Depends(...))` | legacy 형태, 기본값 관련 함정 | `user: Annotated[User, Depends(...)]` |
| 라우트 본문 전체를 `except Exception`으로 감싸기 | 버그를 숨기고 500을 조용한 200으로 바꿈 | 구체적인 예외만 잡고 의미 있는 status로 `HTTPException` |
| 장애 알림이 필요한 작업에 `BackgroundTasks` | 재시도 없음, 워커와 함께 사라짐 | Celery / Arq / RQ |
| `async def` 안에서 sync ORM 세션 사용 | 루프 블로킹, 풀 데드락 가능 | `AsyncSession` |
| Pydantic 모델을 반환하면서 같은 클래스로 `response_model=`도 지정 | 모델이 두 번 생성됨(검증 + 직렬화) | 반환 타입 어노테이션(`-> Model`)만 사용, 또는 dict/ORM 반환 + `response_model` |
| `from app.services.post_service.helpers import ...` 같은 깊은 경로 import, `import *` | 결합도 증가, 리팩터링 어려움 | `from app.services import post_service` |
| `os.getenv(...)`로 설정 직접 읽기, 모듈마다 `Settings()` 생성 | 설정 출처가 흩어짐 | `get_settings()` / `SettingsDep` |
| `pip install`, `requirements.txt` 생성 | uv 환경과 어긋남, lock 불일치 | `uv add` + `uv.lock` 커밋 |
| `.env` 커밋, `.env.example` 미동기화 | 비밀값 유출 / 다른 개발자 실행 실패 | `.env`는 gitignore, 키 추가 시 `.env.example` 갱신 |
| `ChatOpenAI(...)` 등 chat model을 에이전트/서비스에서 직접 생성 | 키 주입·허용 모델 검증·캐시 우회 | `app.core.llm.get_model()` |
| 노드에서 `config["configurable"]["model"]`로 모델을 얻거나 `task:` tag 없이 LLM 호출 | 작업별 모델 설정이 무시되고 작업별 지표에서 빠짐 | `task_model()` + `task_config()` (`app/agents/model_routing.py`) |
| api 레이어에서 `app.agents` import, 그래프 직접 호출 | 레이어 건너뛰기 | `AgentServiceDep`로 services를 통해 호출 |
| 에이전트 그래프를 `compile(checkpointer=...)`로 개별 메모리와 묶기 | lifespan의 공용 checkpointer/store(Postgres)와 분리됨 | `compile()`만 하고 메모리는 lifespan 주입에 맡김 (테스트 제외) |
| ORM `Base.metadata.create_all()`로 테이블 생성 | `data/schema.sql`(정본)과 어긋남, 코멘트에만 있던 제약 누락 | `schema.sql` 적용 (compose / `psql -f`) |
| repository/service에서 `session.commit()` | 요청 단위 트랜잭션과 충돌, 부분 커밋 | `DbSessionDep`의 `begin()` 블록에 맡김 |
| async 세션에서 `relationship` lazy load | `MissingGreenlet` 에러 | `selectinload` / `joinedload`로 명시적 로딩 |
| `os.environ["LANGSMITH_TRACING"] = ...`, teddynote `logging.langsmith()` | 설정 우회, 마스킹(prod) 미적용, 전역 부작용 | `LANGSMITH_*` 설정 → `app/core/tracing.py` |
| LangSmith `user_id`에 이메일·이름, 사용자 ID를 tag로 | 개인정보 외부 전송 / tag 카디널리티 폭증 | 내부 ID를 `metadata.user_id`로만 |
| 인증 도입 후에도 body `user_id`를 신뢰 | 다른 사용자로 위장 가능 | `get_authenticated_user_id` 결과 우선 (`resolve_end_user`) |
| `BaseHTTPMiddleware`로 미들웨어 작성 | SSE 스트리밍 응답 문제, contextvar 전달 불안정 | 순수 ASGI 미들웨어 (`app/api/middleware.py` 참고) |
| 에이전트 메시지·프롬프트·툴 인자, 요청 body를 로그에 기록 | 제조 데이터·개인정보 유출 (CloudWatch 등) | 메타데이터만 (`AgentRunLogger`, access 로그) |
| `logger.info(f"... {value}")`, `print()` | JSON 필드 검색 불가, 포맷 우회 | 고정 메시지 + `extra={...}` |
| `sentence-transformers`/torch/`fastembed`로 쿼리 임베딩, `onnxruntime-gpu` | 이미지 비대화, 적재 벡터와 불일치 위험 | `app.core.embeddings.get_embedder()` (onnxruntime CPU) |
| 검색어를 접두사 없이 임베딩, 다른 모델로 임베딩 | e5는 `query:` 없으면 검색 품질 하락, 모델이 다르면 벡터 공간 불일치 | `Embedder.embed_query()` + `EMBEDDING_MODEL`은 적재 모델과 동일하게 |
| `QDRANT_COLLECTION_KGMP`에 해시 붙은 실제 컬렉션 이름(`capa_kgmp_<해시>`) | 재적재마다 서버 설정 수정·재배포 필요 | alias(`capa_kgmp`) — 적재 쪽이 alias를 옮긴다 |
| 요청/Tool 호출마다 `AsyncQdrantClient(...)` 생성 | 커넥션 풀 재생성, close 누락 시 누수 | lifespan의 `vector_database.client` / `get_vector_search_repository()` |
| `asyncpg` 추가 | LangGraph Postgres checkpointer(psycopg)와 드라이버 이원화 | `psycopg[binary,pool]` |
| async 코드에서 `outliers.score_outliers`/`importance.rf_shap` 등을 직접 호출 | RF+SHAP 수 초 동안 이벤트 루프 블로킹 | `app.core.stats.runner.run_*` |
| 통계 툴 인자로 LLM이 숫자 배열을 넘기게 설계 | 토큰 낭비, 값 환각 | `FeatureTable`은 state(`InjectedState`), LLM은 `*Params`만 |
| 에이전트 툴 안에서 DB 세션을 열어 조회 | 레이어 위반, 트랜잭션·세션 관리 분산 | 서비스가 `InvestigationContextService.build_context`로 미리 만들어 state로 |
| LLM이 낸 5 Why `확인`·근거를 그대로 저장 | 툴로 확인하지 않은 답이 확인으로 보고됨 | `verify_chain` — 성공한 tool_call_id를 가리킨 근거만 인정, 아니면 추정 |
| RCA 그래프 노드에서 DB 조회·결과 저장 | 레이어 위반, LLM 도중 트랜잭션 장기 점유 | 입력은 서비스가 컨텍스트로, 저장은 서비스가 최종 `result`로 |
| 백그라운드 RCA를 요청 단위 세션(`DbSessionDep`) 하나로 실행 | 수 분간 트랜잭션 점유, 진행 단계가 커밋 전까지 안 보임 | `database.transaction()` 단계별 짧은 트랜잭션 |
| 입력 state가 필요한 에이전트를 chat 에이전트로 등록 | `/agents/{id}/invoke`로 컨텍스트 없이 실행됨 | `Agent(..., chat=False)` + 전용 서비스(`run_state`) |
| RCA 진행을 워커 메모리 큐로 SSE에 직접 전달 | 다른 워커의 구독자는 못 받고, 재진입 시 화면이 실제 진행과 어긋남 | DB 진행 기록 기반 스냅샷 (`RcaService.watch_progress`) |
| RCA·CAPA 서비스에서 수율 알림을 만들거나 다시 만들기 | RCA 재실행마다 알림이 늘거나 읽음이 풀림 | 수율 알림은 감지 결과로만 (`notify_yield_event`), 진행 알림은 유형마다 1건 (`notify_report`, `notification_dedup_key`) |
| 보고서 서비스에서 역할만 보고 편집·승인 허용 | 배치를 맡지 않은 같은 역할 사람이 남의 보고서를 승인 | `report_access.lock_for` — 역할 + `incident_report.engineer_id`/`qa_id` |
| 보고서 저장에서 요청에 없는 칸까지 쓰기 | 보내지 않은 칸의 값을 지움 | `model_fields_set` 중 바뀐 칸만 |
| 보고서 저장·승인 요청에 `version`(갱신 일시)을 요구 | 보고서 5종이 값 하나를 공유해 혼자 작업해도 409, 프런트가 값을 계속 관리 | 역할 + 담당자 + 상태 검사 (`report_access.lock_for`), `updated_at`은 응답 표시용 |
| 발생보고서 승인과 RCA 시작을 한 트랜잭션에서 | 승인 트랜잭션이 잡은 incident 행 잠금을 `RcaService.start`가 기다려 교착 | 승인 커밋 → `RcaService.start` (실패는 `rca_error`로 응답) |
| 수 분 걸리는 분석(RCA)을 SSE 연결 안에서 돌리기 | 페이지를 벗어나면 분석이 취소되거나 진행을 잃음 | `POST`로 백그라운드 시작 + `GET …/events` 구독 분리 (짧은 질의응답인 Chat은 같은 요청 SSE) |
| 라우터가 다른 라우터의 SSE 도우미(`_progress_sse` 등)를 import, 서비스가 SSE 문자열을 만듦 | 도메인 라우터 간 결합, services가 HTTP 형식에 묶임 | 서비스는 이벤트 스키마만, 직렬화·헤더는 `app.api.sse` |
| 스트리밍 라우트에서 `DbSessionDep` 사용 | LLM 스트리밍 동안 트랜잭션·커넥션 점유 | `FunctionDbSessionDep`로 받아 스트림 전에 적재 완료 |
| 채팅 맥락을 클라이언트가 들고 다니게(`context`·`history` 요청 필드) | 위변조·누락, 긴 대화 관리 불가 | 서버가 thread 단위 세션(checkpointer) + `compact` 요약 |
| 툴 결과·컨텍스트·LLM 출력(pydantic)을 세션 state에 남김 | checkpoint 비대화, msgpack 역직렬화 경고·차단 | 턴 임시 값은 `finalize`/`compact`가 비움, 세션은 dict·메시지만 |
| 물어보기 턴을 SSE 제너레이터 안에서 실행 | `done` 뒤 연결을 닫으면 턴이 취소되어(`durability="exit"`) 대화가 저장되지 않음 | `ChatTurnRegistry` 태스크로 실행, SSE는 큐만 읽기 |
| 지식 질문에도 배치 데이터를 적재·focus를 덮어씀 | 빈 DB에서 실패, 다음 배치 후속 질문이 맥락을 잃음 | 배치 후보·관심 배치가 없으면 적재 안 함, knowledge/other는 세션 대상 유지 |
| 결측값을 0으로 채워 차이·평균 계산 | 없는 기록이 실제 값처럼 보고됨 | `null` + `missing`/`n_missing`, Chat은 `missing_value` issue |
| 근거(변수 데이터) 없는 원인 질문에 LLM이 그럴듯하게 답하게 둠 | 확인되지 않은 원인을 사실처럼 답함 | `resolve_targets`가 `insufficient_evidence` → "확정할 수 없습니다" |
| 툴 오류를 메시지 문자열 내용으로 구별 | 문구가 바뀌면 상태 구별이 깨짐 | `[code] …` 형식 + `parse_tool_error` |
| 공용 툴이 에이전트 state 전체 모양(TypedDict)에 의존 | state 설계가 바뀔 때마다 툴 수정 | `build_stats_tools(context_key)` — 컨텍스트 키 하나만 |
| 진행 단계를 dict 그대로 `get_stream_writer()`에 쓰기 | `AgentService`가 메시지 변환 실패 → SSE error | `app.agents.progress.emit_step()` |
| Holm 보정 하나 때문에 `statsmodels` 추가 | 의존성 증가 | `app.core.stats.hypothesis.holm` |
| RF `min_samples_leaf=1`(sklearn 기본)로 SHAP 계산 | 트리가 깊어 SHAP이 10배 이상 느려짐 | `RfShapParams` 기본값(5) 유지 |
| 통합 테스트에서 DB mock | mock과 실제 동작이 어긋나 운영에서 터짐 | 실제 DB(testcontainers, 임시 스키마) + 인증/외부 서비스만 `dependency_overrides` |

## Quick reference

| 상황                                  | 해결                                                |
|--------------------------------------|-----------------------------------------------------|
| Non-blocking I/O                     | `async def` 라우트 + `await`                         |
| Blocking I/O (async 클라이언트 없음)   | `def` 라우트 (threadpool)                            |
| async 라우트에서 sync 라이브러리 호출   | `await run_in_threadpool(fn, *args)`                |
| CPU-intensive 작업                    | Celery / Arq / RQ 워커                               |
| 새 API 추가                           | schemas → (models → repositories) → services → deps → `api/v1/{domain}.py` → `api/v1/router.py` |
| DB 기준 요청 검증                      | 조회 + 검증 + 반환하는 의존성                          |
| 검증 로직 재사용                       | 의존성 체이닝                                        |
| 의존성 주입                            | `Annotated[T, Depends(...)]` (`app/api/deps.py`)    |
| 요청 단위 의존성 캐시                   | 기본 동작 — 같은 `Depends(x)`는 한 번 실행             |
| 설정 읽기                              | `SettingsDep` / `get_settings()` (`app/core/config.py`) |
| 비밀값                                 | `SecretStr` + `.env` (커밋 금지)                     |
| 커스텀 datetime 직렬화                  | `@field_serializer` (`app/schemas/base.py`)         |
| 짧은 fire-and-forget 작업              | `BackgroundTasks`                                   |
| 신뢰성/스케줄/무거운 작업               | Celery / Arq / RQ                                   |
| JWT decode                           | `PyJWT` (`import jwt`)                              |
| Async DB                             | SQLAlchemy 2.x async (`AsyncSession`) + psycopg v3  |
| DB 세션 주입                            | `DbSessionDep` (요청 단위 트랜잭션)                   |
| 스키마 변경                             | ERD → `data/schema.sql` → `app/models/` → `pytest tests/db` |
| 로컬 DB                                | `docker compose up -d` (`down -v`로 재생성)          |
| 로그 남기기                             | `logging.getLogger(__name__)` + `extra={...}`        |
| 요청·실행 ID를 로그에 붙이기              | `bind_log_context(...)` (요청 ID는 미들웨어가 자동)     |
| LangSmith 트레이싱 켜기                  | `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY`       |
| 사용자별 트레이스 보기                    | LangSmith 필터 `metadata_key = user_id`              |
| 로그 → 트레이스                          | 로그의 `run_id` = LangSmith 루트 run id              |
| 다른 트레이서(Langfuse 등) 추가           | `get_agent_service`에서 `AgentService(callbacks=[...])` |
| 이상치·검정·변수 중요도 분석             | `app.core.stats.runner.run_*(FeatureTable, *Params)` |
| RCA·CAPA 에이전트 입력 데이터            | `InvestigationContextService.build_context(incident_id)` |
| 에이전트에 조회·통계·규정 검색 툴 붙이기   | `build_investigation_tools(context_key)` + `search_regulation` (사내 SOP는 `search_sop`) |
| RCA에 원인 논문 근거 붙이기                | `search_literature` (playbook 자재·측정·환경, `확인`에는 세지 않음) |
| 에이전트 진행 단계 화면 갱신              | `emit_step(stage, text, **data)` (`app/agents/progress.py`) |
| RCA 분석 시작·진행·결과                   | `POST /api/v1/rca/{id}` → `GET …/events`(SSE) → `GET /api/v1/rca/{id}` |
| 입력 state로 에이전트 끝까지 실행          | `AgentService.run_state(agent_id, state, on_custom=...)` |
| 입력 state로 에이전트 실행하며 토큰·진행 받기 | `AgentService.prepare_state(...)` → `stream_state(run)` |
| 배치 번호로 분석 컨텍스트                  | `InvestigationContextService.build_batch_context(batch_nos)` (제품·공정별: `build_batch_contexts`) |
| 물어보기 (질문 → SSE 답변)                 | `POST /api/v1/chat/threads` → `POST …/{thread_id}/messages` → `status`·`delta` … `done`/`error` |
| 물어보기 화면 다시 열기                     | `GET /api/v1/chat/threads/{thread_id}` |
| 수율 감지 결과로 알림 만들기                 | `POST /api/v1/notifications/yield-events` (또는 `NotificationService.notify_yield_event`) |
| 알림 목록·배지·읽음·실시간                   | `GET /api/v1/notifications` · `…/unread-count` · `POST …/{id}/read` · `GET …/events`(SSE) |
| SSE 응답 만들기                            | `app.api.sse` (`sse_response`, `event`, `data`) |
| 수율 대시보드 상단 그래프                   | `GET /api/v1/campaigns/active?product_code=` (수율 상하한은 `mo_step`, 운영 여부는 `campaign.status`) |
| 과거 이력 조회 | `GET /api/v1/campaigns/history?product_code=&period=3m\|6m\|1y\|all` (또는 `date_from`·`date_to`). 기간 안에 완료 배치가 하나라도 있는 캠페인(운영 중·종료)의 완료 배치 전부 + 그 캠페인의 예정 배치(`state` = `예정`, 수율·완료 일시 null, `planned_count`). 진행 중 배치는 빠지므로 `state`는 조치 필요·종결·정상·예정 4개. 기간은 가장 최근 완료일 기준 |
| 수율 대시보드 배치 카드 | `GET /api/v1/batches/{batch_no}/card` (공정 상태는 `mo_step` + `br_step` + 열린 사건, 비교는 같은 주성분 로트 배치 평균) |
| 라이브 시연 배치 적재·초기화 | `POST` · `DELETE /api/v1/demo/batches/851` |
| 라이브 시연 CAPA 조치 수행 | `POST /api/v1/demo/capa/{incident_id}/actions` (CA·PA 한 번에, 조치 후 배치 852가 없으면 적재 → 유효성 평가) |
| 유효성 평가 저장·승인 | `PATCH /api/v1/capa/{id}/effectiveness` · `POST …/effectiveness/approve` |
| CAPA 보고서 승인 (유효성 평가 뒤) | `POST /api/v1/capa/{id}/report/approve` |
| 보고서 진행 알림 만들기 | `notification_service.notify_report(...)` — 상태 변경과 같은 트랜잭션 |
| 보고서 목록·처리 대기 카드                   | `GET /api/v1/incidents` · `…/summary` · `…/{id}/lifecycle` |
| 보고서 목록 자동 갱신                        | `GET /api/v1/incidents/events`(SSE) → 목록·카드 다시 조회 |
| 보고서 저장·승인 권한·상태 검사               | `report_access.lock_for(...)` (역할 + 배치 담당자 + 진행 상태) |
| 보고서 상태 전이 규칙                        | `report_workflow.EDIT_STEPS` / `APPROVE_STEPS` |
| 스트리밍 라우트의 DB 세션                   | `FunctionDbSessionDep` (`scope="function"`) |
| 새 에이전트 추가                        | `app/agents/{name}.py` → `agent_registry.register(...)` |
| 에이전트에서 LLM 사용                   | `task_model(factory, config, ModelTask.X)` + `task_config(config, ModelTask.X)` (작업 없는 그래프는 `get_model(config["configurable"]["model"])`) |
| 작업별 모델 바꾸기                       | `.env`의 `MODEL_{LIGHT,STANDARD,TOOL,HEAVY}`(+`_REASONING_EFFORT`)·`MODEL_TASK_OVERRIDES` |
| 모델 조합 비교                          | `demo_scenario.py --server-log … --label …` → `compare_models.py` |
| 에이전트 대화 메모리                     | lifespan이 주입하는 checkpointer/store (`AGENT_MEMORY_BACKEND`: memory / postgres), 읽기는 `AgentService.get_state` |
| HTTP 테스트 클라이언트                  | `httpx.AsyncClient` + `ASGITransport` + `@pytest.mark.anyio` |
| 테스트에서 의존성 교체                  | `app.dependency_overrides[dep] = fake`              |
| 의존성 추가                            | `uv add` / `uv add --dev`                           |
| Lint + format                        | `uv run ruff check --fix .` + `uv run ruff format .` |
