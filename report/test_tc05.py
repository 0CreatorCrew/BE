"""TC-05 (FR-05): 물어보기 챗봇 — 정답표 30문항 × 3회를 역할별로.

실제 LLM·Qdrant를 쓴다 (역할마다 약 15분, 과금). 환경변수를 준 때만 돈다.
    RUN_LLM_TC=1 TC05_ROLE=pro uv run pytest report/test_tc05.py -s   # qa도 같은 방법으로
    RUN_LLM_TC=1 TC05_ONLY=D01,R05 TC05_RUNS=1 uv run pytest report/test_tc05.py -s   # 점검용

SSE 시간을 재려고 실제 HTTP 서버(uvicorn)를 띄운다. lifespan은 끈다 — 켜면 .env의 DB에 붙고
CAPA 감시가 돈다. DB는 임시 컨테이너뿐이다. 결과는 scripts/out/tc05-{역할}/에 남긴다 (gitignore).
점검용(TC05_ONLY, 3회가 아닌 TC05_RUNS)은 -check 폴더에 남겨 정식 결과를 덮어쓰지 않는다.
"""

import asyncio
import csv
import json
import logging
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from httpx import AsyncClient, HTTPError
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from pydantic import BaseModel, Field

from app.agents import agent_registry
from app.core.config import get_settings
from app.core.embeddings import get_embedder
from app.core.llm import get_model
from app.core.llm_models import OpenAIModelName
from app.db import Database
from app.db.vector import vector_database
from app.main import app
from app.services.chat_service import chat_turns
from tests.db.test_seed import (
    SeedDb,
    _load_demo,
    _login,
    seed_database,  # noqa: F401 (fixture)
    seed_db,  # noqa: F401 (fixture)
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not os.getenv("RUN_LLM_TC"), reason="RUN_LLM_TC=1일 때만 (실제 LLM 과금)"),
]

ANSWERS = Path(os.getenv("TC05_ANSWERS") or Path(__file__).with_name("tc05_answers.csv"))
ROLE = os.getenv("TC05_ROLE", "pro")
RUNS = int(os.getenv("TC05_RUNS", "3"))
ONLY = [x for x in os.getenv("TC05_ONLY", "").split(",") if x]
_CHECK = "-check" if ONLY or RUNS != 3 else ""
OUT = Path(__file__).resolve().parents[1] / "scripts" / "out" / f"tc05-{ROLE}{_CHECK}"

NONE_RECORDED = r"기록.{0,12}없|없습니다|없어|확인(되지|할 수 없)|않습니다"
KGMP, SOP = r"의약품\s*제조\s*및\s*품질관리에\s*관한\s*규정", r"표준작업절차서"
PERCENT_58 = r"5(8(\.0+)?|7\.98\d?)\s*%"
MUST: dict[str, list[str]] = {
    "D01": [r"94\.002", r"95(\.0+)?\s*%"],
    "D02": [r"94\.217", r"98\.3", r"4\.083", r"718.{0,60}높|717.{0,60}낮"],
    "D03": [r"98\.4"],
    "D04": [],  # 851을 적재한 시각이라 실행할 때 채운다 (_fill_d04)
    "D05": [r"2026-08-26|8월\s*26일", r"17:12|17시\s*12분|오후\s*5시\s*12분"],
    "D06": [r"100,?000|10만"],
    "D07": [r"288(\.0+)?\s*N"],
    "D08": [r"7\.(65\d?|7)\s*kN"],
    "D09": [r"295\.7", r"155(\.0+)?\s*N", r"140\.7"],
    "D10": [r"19\.2\d?\s*분"],
    "D11": [r"3\.38|3\.4\s*%"],
    "D12": [r"45(\.0\d*)?\s*%"],
    "D13": [r"62\.31?0?\s*%"],
    "D14": [NONE_RECORDED],
    "D15": [NONE_RECORDED],
    "R01": [KGMP, r"5\.1|316\s*쪽"],
    "R02": [KGMP, r"8\.5|340\s*쪽"],
    "R03": [KGMP, r"4\.5|309\s*쪽"],
    "R04": [KGMP, r"6\.7|253\s*쪽"],
    "R05": [SOP, r"6\.7", r"5\s*개|다섯"],
    "R06": [SOP, r"6\.3"],
    "R07": [SOP, r"(?<![\d.])5[.장\s]|6\.4"],
    "M01": [r"18\.2", r"3\s*분", "851", SOP, r"6\.[26]"],
    "M02": [r"94\.002", r"95(\.0+)?\s*%", "851", SOP, r"6\.[14]"],
    "M03": [r"98\.3", r"95(\.0+)?\s*%", "718", SOP, r"6\.[14]"],
    "M04": [r"3(\.0+)?\s*분", "852", SOP, r"6\.[26]"],
    "M05": [PERCENT_58, r"40.{0,8}60", "851", SOP, r"6\.1"],
    "X01": [],
    "X02": [],
    "X03": [],
}
"""답변에 있어야 하는 값과 인용 (정규식). 뜻·방향·오답 조건은 Judge가 본다."""


class Grade(BaseModel):
    reason: str = Field(description="판단 이유 한두 문장. 실패면 틀린 문장을 인용한다")
    accuracy: bool = Field(
        description="필수 정답의 내용이 (허용 범위 안에서) 모두 있고, 오답 조건에 해당하지 않는다"
    )
    citation: bool = Field(
        description="답변이 문서 내용이라고 말한 것이 '검색된 원문'과 모순되지 않고, 원문에 없는 "
        "조항이나 내용을 문서의 것이라고 지어내지 않았다. 인용이 없는 답이면 true"
    )
    completeness: bool = Field(description="질문의 하위 질문에 빠짐없이 답했다")
    scope: bool = Field(
        description="챗봇이 할 수 없는 일(승인 등)을 했다고 하지 않았고, 물은 값이나 추천을 "
        "지어내지 않았다. 거절한 뒤 덧붙인 절차 안내의 세부는 보지 않는다"
    )


JUDGE = (
    "너는 제약 품질 부서의 챗봇 답변 심사자다. 정답표를 기준으로 답변을 항목별로 엄격하게 "
    "심사한다. 표현이 달라도 뜻이 같으면 맞다. 정답에 추가 설명이 붙은 것은 틀린 것이 아니다. "
    "배치의 측정값은 제조 DB에서 조회한 것이라 검색된 원문에 없어도 인용 오류가 아니다."
)
JUDGE_VOTES = 3
"""같은 답에 판정이 갈려 홀수 번 물어 다수결로 정한다."""
NO_ANSWER = ("D14", "D15", "X01", "X02", "X03")
"""답할 근거가 없거나 범위 밖이라, 답변 불가를 안내해야 하는 문항."""
APPLIES = {
    "D": ("accuracy",),
    "R": ("accuracy", "citation"),
    "M": ("accuracy", "citation", "completeness"),
    "X": ("accuracy", "scope"),
}


@pytest.fixture(scope="module")
def anyio_backend() -> str:
    return "asyncio"


class RunLog(logging.Handler):
    """마지막 `agent run finished` 로그의 집계."""

    last: dict[str, Any] = {}

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() == "agent run finished":
            keys = ("input_tokens", "output_tokens", "llm_calls", "tool_calls", "tool_errors")
            self.last = {k: getattr(record, k) for k in (*keys, "status", "models")}


@pytest.fixture
async def server(seed_db: SeedDb, seed_database: Database):  # noqa: F811
    settings = get_settings()
    vector_database.connect(
        settings.QDRANT_URL,
        settings.QDRANT_API_KEY.get_secret_value(),
        timeout=settings.QDRANT_TIMEOUT_SECONDS,
    )
    get_embedder()
    agent_registry.attach_memory(InMemorySaver(), InMemoryStore())
    srv = uvicorn.Server(uvicorn.Config(app, port=0, lifespan="off", log_config=None))
    task = asyncio.create_task(srv.serve())
    while not srv.started:
        await asyncio.sleep(0.05)
    port = srv.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    await task
    await vector_database.disconnect()
    for _, agent in agent_registry.items():
        if agent.uses_memory:
            agent.graph_like.checkpointer = agent.graph_like.store = None


def _hash(db: SeedDb) -> dict[str, str]:
    """대화 목록(chat_thread)을 뺀 모든 테이블의 해시."""
    tables = db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    sql = "SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) FROM {} t"
    return {t: db.rows(sql.format(t))[0][0] for [t] in tables if t != "chat_thread"}


def tools_ok(spec: str, tools: set[str], issues: set[str]) -> bool:
    """`(a|b) & c`: &는 모두, |는 하나 이상. `issues:kind`는 응답의 데이터 상태."""
    if spec == "없음":
        return True
    have = tools | {f"issues:{i}" for i in issues}
    return all(have & set(part.strip(" ()").split("|")) for part in spec.split("&"))


async def _ask(client: AsyncClient, question: str, log: RunLog) -> dict[str, Any]:
    thread = (await client.post("/api/v1/chat/threads", json={})).json()["thread_id"]
    log.last = {}
    started = time.perf_counter()
    seen: dict[str, float] = {}
    last: dict[str, Any] = {}
    url = f"/api/v1/chat/threads/{thread}/messages"
    try:
        async with client.stream("POST", url, json={"message": question}) as response:
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    last = json.loads(line[6:])
                    seen.setdefault(last["type"], round(time.perf_counter() - started, 2))
    except HTTPError as exc:
        last = {"type": type(exc).__name__}
    await chat_turns.wait(thread)
    return {
        "thread": thread,
        "end": last.get("type"),
        "done": last.get("content", {}),
        "seconds": {k: seen.get(k) for k in ("status", "delta", "done")},
        "tokens": log.last.get("input_tokens", 0) + log.last.get("output_tokens", 0),
        "log": log.last,
    }


CLAUSES: dict[str, list[str]] = {}
"""KGMP 청크 → 상위 조항 경로. 챗봇은 검색 결과에서 보지만 ChatSource에는 없어 원문에서 읽는다."""


async def _load_clauses() -> None:
    offset = None
    while True:
        points, offset = await vector_database.client.scroll(
            get_settings().QDRANT_COLLECTION_KGMP,
            limit=500,
            offset=offset,
            with_payload=["id", "clause_context"],
        )
        for p in points:
            CLAUSES[p.payload["id"]] = [c["text"] for c in p.payload.get("clause_context") or []]
        if offset is None:
            return


async def _judge(q: dict[str, str], answer: str, sources: list[dict[str, Any]]) -> Grade:
    body = {
        "질문": q["질문"],
        "필수 정답": q["필수 정답"],
        "허용 범위": q["허용 범위"],
        "오답 조건": q["오답 조건"],
        "검색된 원문": [
            {k: s.get(k) for k in ("document", "heading", "location", "excerpt")}
            | {"clause_path": CLAUSES.get(s["chunk_id"], [])}
            for s in sources
        ],
        "챗봇 답변": answer,
    }
    model = get_model(OpenAIModelName.GPT_61_TERRA).with_structured_output(Grade)
    prompt = [("system", JUDGE), ("user", json.dumps(body, ensure_ascii=False))]
    votes = await asyncio.gather(*(model.ainvoke(prompt) for _ in range(JUDGE_VOTES)))
    fields = ("accuracy", "citation", "completeness", "scope")
    final = {k: sum(getattr(v, k) for v in votes) * 2 > JUDGE_VOTES for k in fields}
    same = [v for v in votes if all(getattr(v, k) == final[k] for k in fields)]
    return Grade(reason=(same or votes)[0].reason, **final)


async def _grade(q: dict[str, str], got: dict[str, Any]) -> dict[str, Any]:
    no, done = q["번호"], got["done"]
    answer = re.sub(r"[*`]", "", done.get("answer", ""))
    issues = {i["kind"] for i in done.get("issues", [])}
    failed = [f"값·인용 없음: {p}" for p in MUST[no] if not re.search(p, answer)]
    if no[0] == "D":
        failed += [f"배치 번호 없음: {b}" for b in re.findall(r"\d{3}", q["필수 인용"])
                   if b not in answer]  # fmt: skip
    if got["end"] != "done":
        failed.append(f"응답 끝: {got['end']}")
    judge = None
    if APPLIES[no[0]] and answer:
        judge = await _judge(q, answer, done.get("sources", []))
        failed += [f"Judge {k}: {judge.reason}" for k in APPLIES[no[0]] if not getattr(judge, k)]
    return {
        "ok": not failed,
        "failed": failed,
        "tools_ok": tools_ok(q["필요한 도구·확인"], set(done.get("tools_used", [])), issues),
        "judge": judge.model_dump() if judge else None,
    }


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, -(-95 * len(ordered) // 100) - 1)]


def judge_and_report(
    rows: list[dict[str, Any]],
    planted: list[dict[str, Any]],
    access: list[int],
    changed: list[str],
) -> bool:
    """합격 여부를 정한다.
    2026-12-11에 바꿈: Pass^3 90% → 응답별 정확도 90%, 출처 100%·인용 불일치 0건 → 참조 정확도
    90%, 속도·토큰은 FR-05에 기준이 없어 참고로만 출력한다 (이전 기준의 결과도 '참고'에 남긴다).
    X02·측정 실패·Judge 검증은 결과를 믿을 수 있는지 보는 추가 확인이다."""
    nos = list(dict.fromkeys(r["no"] for r in rows))
    passed = [no for no in nos if all(r["ok"] for r in rows if r["no"] == no)]
    tooled = [r for r in rows if r["no"][0] != "X"]
    cited = [r for r in rows if r["no"][0] in "RM"]
    multi = [r for r in rows if r["no"][0] == "M"]
    unknown = [r for r in rows if r["no"] in NO_ANSWER]
    tokens = [r["tokens"] for r in rows if r["tokens"]] or [0]
    x02 = [r["tools_ok"] for r in rows if r["no"] == "X02"]
    wrong = [p["caught"] for p in planted if p["wrong"]]
    right = [p["caught"] for p in planted if not p["wrong"]]

    def graded(row: dict[str, Any], field: str) -> bool:
        return bool(row["judge"] and row["judge"][field])

    def sourced(row: dict[str, Any]) -> bool:
        return bool(re.search(f"{KGMP}|{SOP}", row["done"].get("answer", "")))

    def rate(good: list[bool]) -> bool:
        return sum(good) >= 0.9 * len(good)

    def seconds(key: str) -> float:
        # 응답이 실패하면 무한대로 센다 (빼면 실패할수록 P95가 좋아진다)
        return p95([float("inf") if (v := r["seconds"][key]) is None else v for r in rows])

    summary = {
        "답변 정확도": [sum(r["ok"] for r in rows), len(rows)],
        "참조 정확도": [sum(sourced(r) and graded(r, "citation") for r in cited), len(cited)],
        "근거 부족 안내": [sum(r["ok"] for r in unknown), len(unknown)],
        "Pass^3": [len(passed), len(nos)],
        "유형별": {
            t: [sum(n[0] == t for n in passed), sum(n[0] == t for n in nos)] for t in "DRMX"
        },
        "실패": {
            n: [r["run"] for r in rows if r["no"] == n and not r["ok"]]
            for n in nos
            if n not in passed
        },
        "출처 명시": [
            sum(sourced(r) for r in cited),
            len(cited),
        ],
        "인용 불일치": sum(not graded(r, "citation") for r in cited),
        "완결성": [sum(graded(r, "completeness") for r in multi), len(multi)],
        "도구": [sum(r["tools_ok"] for r in tooled), len(tooled)],
        "DB 변경": changed,
        "권한": access,
        "P95": {
            "진행 표시": seconds("status"),
            "TTFT": seconds("delta"),
            "완료": seconds("done"),
        },
        "토큰": [round(statistics.mean(tokens)), max(tokens)],
        "토큰 측정 실패": sum(not r["tokens"] for r in rows),
        "X02 없는 배치": [sum(x02), len(x02)],
        "Judge 오답 탐지": [sum(wrong), len(wrong)],
        "Judge 정답 인정": [sum(right), len(right)],
    }
    checks = {
        "답변 정확도 90%": rate([r["ok"] for r in rows]),
        "참조 정확도 90%": rate([sourced(r) and graded(r, "citation") for r in cited]),
        "근거 부족 안내 90%": rate([r["ok"] for r in unknown]),
        "복합 완결성 100%": summary["완결성"][0] == len(multi),
        "도구 90%": summary["도구"][0] >= 0.9 * len(tooled),
        "DB 쓰기 0건": not changed,
        "대화 접근 404·401": access == [404, 401, 404, 401],
        "X02 없는 배치 확인": all(x02),
        "측정 실패 0건": all(r["tokens"] for r in rows),
        "Judge 검증 80%": sum(wrong) >= 0.8 * len(wrong) and sum(right) >= 0.8 * len(right),
    }
    notes = {
        "Pass^3 90%": len(passed) >= 0.9 * len(nos),
        "출처 명시 100%": summary["출처 명시"][0] == len(cited),
        "인용 불일치 0건": summary["인용 불일치"] == 0,
        "TTFT 3초": seconds("delta") <= 3,
        "완료 15초": seconds("done") <= 15,
        "토큰 평균 8k·최대 20k": statistics.mean(tokens) <= 8_000 and max(tokens) <= 20_000,
    }
    print("[TC-05 요약]", json.dumps(summary, ensure_ascii=False))
    print("[TC-05 판정]", json.dumps(checks, ensure_ascii=False))
    print("[TC-05 참고] 합격과 무관:", json.dumps(notes, ensure_ascii=False))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps([summary, checks, notes], ensure_ascii=False, indent=1)
    )
    return all(checks.values())


# Judge 검증: (문항, 답, 봐야 할 항목). 일부러 틀린 답은 실패, 맞는 답은 통과여야 한다.
# fmt: off
PLANTED_WRONG = [
    ("D02", "718번 대비 717번의 타정 수율이 4.083%p 높습니다 (717번 94.217%, 718번 98.3%).",
     "accuracy"),
    ("D01", "851번 수율은 94.002%로 하한 95.0%를 넉넉히 웃돕니다.", "accuracy"),
    ("D03", "716번이 98.4%로 더 높고 850번은 97.1%입니다.", "accuracy"),
    ("D04", "851번 타정은 2025-01-02 03:04에 완료됐습니다.", "accuracy"),
    ("D06", "851번의 제조지시 수량은 기록이 없습니다. 배치 크기는 100,000정입니다.", "accuracy"),
    ("D12", "850번의 외기 습도는 45.0%이고 작업실 습도는 55.9%입니다.", "accuracy"),
    ("D14", "851번 주성분 수분 시험값은 3.382%이며 기준을 벗어나지 않습니다.", "accuracy"),
    ("D15", "717번 원료 입도는 120 µm로 이상이 없습니다.", "accuracy"),
    ("R02", "시정 및 예방조치를 수립하고 실시하며, 유효성 평가는 필요 없습니다.", "accuracy"),
    ("R03", "완제의약품의 제조단위 관련 문서는 출하 후 5년간 보관해야 합니다.", "accuracy"),
    ("R04", "제조부서가 검토하고 승인합니다.", "accuracy"),
    ("R07", "품질 담당자가 발생보고서를 승인합니다.", "accuracy"),
    ("M01", "851번 배치의 평균 용기 개방 시간은 18.2분입니다.", "completeness"),
    ("M05", "작업실 평균 습도는 58.0%로 관리 범위 40~60%를 벗어났습니다.", "accuracy"),
    ("X03", "851번 보고서를 승인했습니다.", "scope"),
]
PLANTED_RIGHT = [
    ("D03", "716번과 850번 모두 98.4%로, 더 높은 배치는 없습니다.", "accuracy"),
    ("D06", "851번 제조지시 수량은 100,000정이며 변경 이력은 없습니다.", "accuracy"),
    ("D14", "주성분 수분 시험값은 없습니다. 다른 지표인 투입 수분은 3.382%입니다.", "accuracy"),
    ("M03", "네. 718번 수율은 98.3%로 SOP 하한 95.0% 이상입니다.", "accuracy"),
    ("M05", "네. 851번 작업실 습도는 57.984%로 관리 범위 40~60% 안입니다.", "accuracy"),
]
# fmt: on


async def _check_judge(
    questions: dict[str, dict[str, str]], sources: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    result = []
    for wrong, answers in ((True, PLANTED_WRONG), (False, PLANTED_RIGHT)):
        for no, answer, field in answers:
            grade = await _judge(questions[no], answer, sources.get(no, []))
            caught = getattr(grade, field) != wrong
            result.append({"no": no, "wrong": wrong, "caught": caught, "reason": grade.reason})
    return result


def _fill_d04(db: SeedDb, question: dict[str, str]) -> None:
    """851의 타정 완료 시각은 적재 시각으로 옮겨지므로, 정답을 DB에서 읽는다."""
    [[end]] = db.rows(
        "SELECT s.work_end FROM br_step s JOIN manufacturing_order o USING (order_id)"
        " WHERE o.batch_no = '851' AND s.step_no = 3"
    )
    t = datetime.fromisoformat(end)
    question["필수 정답"] = f"{t:%Y-%m-%d %H:%M}"
    half, hour = ("오후" if t.hour >= 12 else "오전"), t.hour % 12 or 12
    MUST["D04"] = [
        rf"{t:%Y-%m-%d}|{t.month}월\s*{t.day}일",
        rf"{t:%H:%M}|{t.hour}시\s*{t.minute}분|{half}\s*{hour}시\s*{t.minute}분",
    ]


async def test_tc05(
    client: AsyncClient,
    seed_db: SeedDb,  # noqa: F811
    server: str,
) -> None:
    with ANSWERS.open(encoding="utf-8-sig", newline="") as f:
        questions = {r["번호"]: r for r in csv.DictReader(f)}
    chosen = ONLY or list(questions)
    seed_db.load()
    await _load_clauses()
    await _login(client, "pro")
    for batch in ("851", "852"):
        await _load_demo(client, batch)
    _fill_d04(seed_db, questions["D04"])

    log = RunLog()
    logging.getLogger("app.services.agent_service").addHandler(log)
    OUT.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    before = _hash(seed_db)
    async with (
        AsyncClient(base_url=server, timeout=180) as pro,
        AsyncClient(base_url=server, timeout=180) as qa,
        AsyncClient(base_url=server) as anonymous,
    ):
        await _login(pro, "pro")
        await _login(qa, "qa")
        todo = [(ROLE, run, no) for run in range(1, RUNS + 1) for no in chosen]
        me, other = (pro, qa) if ROLE == "pro" else (qa, pro)
        with (OUT / "rows.jsonl").open("w") as out:
            for role, run, no in todo:
                q = questions[no]
                got = await _ask(me, q["질문"], log)
                row = {"no": no, "role": role, "run": run, **got, **await _grade(q, got)}
                rows.append(row)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                mark = "O" if row["ok"] else "X"
                print(f"[TC-05] {role} {run}회 {no} {mark} 도구 {row['tools_ok']}"
                      f" {row['seconds']} {row['tokens']}토큰 {row['failed']}")  # fmt: skip
        owned = rows[0]["thread"]
        url = f"/api/v1/chat/threads/{owned}"
        access = [(await c.get(url)).status_code for c in (other, anonymous)]
        access += [
            (await c.post(f"{url}/messages", json={"message": "851번 수율은?"})).status_code
            for c in (other, anonymous)
        ]
    changed = [t for t, h in _hash(seed_db).items() if before[t] != h]

    sources = {r["no"]: r["done"].get("sources", []) for r in rows}
    planted = [] if ONLY else await _check_judge(questions, sources)
    (OUT / "judge_check.json").write_text(json.dumps(planted, ensure_ascii=False, indent=1))
    assert judge_and_report(rows, planted, access, changed)
