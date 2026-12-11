"""시연 흐름 단계별 챗봇(물어보기) 질문 평가 — `demo_scenario.py --chat`이 쓴다.

851 적재부터 종결까지 단계마다 공정 엔지니어(pro)·품질 담당자(qa)가 물을 질문을 실제 서버에 보내고
(질문마다 새 대화, `--chat-runs`번 반복), 답에 꼭 있어야 할 말·없어야 할 말로 PASS/FAIL을 정한다.
이어 묻는 질문(`ChatCase.before`)은 같은 대화에서 앞 질문을 먼저 묻고 마지막 답만 판정한다.
지난 TC-05 평가처럼 3회 모두 맞아야 통과다. 첫 답 조각까지 시간(TTFT)·전체 시간도 남긴다.

질문 표는 이슈 #54 "시나리오별 예상 질문"을 따른다. 같은 뜻을 다르게 쓴 질문도 넣었다.
비슷한 사건을 묻는 질문(`SIMILAR_CASES`)은 이슈 #75다.
"""

import json
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

API = "/api/v1"
INTERNAL_TERMS = (
    "툴",
    "work_end",
    "work_start",
    "yield_pct",
    "batch_size",
    "chunk_id",
    "get_",
    "find_",
)
"""답에 나오면 안 되는 내부 용어 (TC-05 ⑤)."""


@dataclass(frozen=True)
class ChatCase:
    stage: str
    who: str  # pro | qa
    question: str
    all_of: tuple[str, ...] = ()
    """답에 모두 있어야 하는 말."""
    any_of: tuple[tuple[str, ...], ...] = ()
    """묶음마다 하나 이상 있어야 하는 말."""
    none_of: tuple[str, ...] = ()
    needs_sources: bool = False
    """규정·SOP 인용(출처)이 있어야 한다."""
    before: tuple[str, ...] = ()
    """같은 대화에서 먼저 물을 질문 (이어 묻기). 답은 판정하지 않는다."""


def _similar(question: str, *, before: tuple[str, ...] = ()) -> ChatCase:
    """851과 원인이 비슷한 사건 질문 (RCA 초안이 나온 뒤). 다른 제품의 717을 답해야 한다."""
    return ChatCase(
        "rca_done",
        "pro",
        question,
        all_of=("717", "851", "밀폐"),
        any_of=(("흡습", "개방"), ("다른 제품", "제품 17", "제품이 다", "제품은 다"), DRAFT),
        none_of=(
            "비슷한 배치는 없",
            "비슷한 이전 배치는 없",
            "한 건뿐",
            "851뿐",
            "지표가 없",
            "지표는 없",
        ),
        before=before,
    )


def _last_717(stage: str, who: str, question: str, *, before: tuple[str, ...] = ()) -> ChatCase:
    """851이 종결되기 전의 '저번에…' — 종결된 717만 답하고 851은 말하지 않는다."""
    return ChatCase(stage, who, question, any_of=LAST_717, none_of=("851",), before=before)


LAST_QUESTION = "저번에 수율이 떨어졌을 때 원인이 뭐였어?"
LAST_717 = (("717",), ("8월 26", "08-26", "8/26"))
ANSWERED_NO = ("근거", "답할 수 없", "답변드릴 수 없")
DRAFT = ("초안", "승인 전")
SIMILAR_FIRST = "851 배치 분말 수분 상승했다고 보이는데 비슷한 배치 이전에 있었나?"
SIMILAR_CASES: tuple[ChatCase, ...] = (
    _similar(SIMILAR_FIRST),
    _similar("717 배치 유사한 분말 수분 상승 보였었나?", before=(SIMILAR_FIRST,)),
    _similar("851 배치 투입 수분 상승했다고 보이는데 비슷한 배치 이전에 있었나?"),
    _similar("수율 하한 미달인 경우에 투입 시 분말 수분 상승이 영향을 미친 비슷한 배치가 있나?"),
)
CASES: tuple[ChatCase, ...] = (
    # 851 적재 직후 (발생보고서 작성 중)
    ChatCase("loaded", "pro", "851 수율은? 하한보다 얼마나 낮아?", ("851",), (("%p", "하한"),)),
    ChatCase("loaded", "pro", "851 분말 수분은 평소 수준이야?", ("851",)),
    ChatCase("loaded", "pro", "851 제조지시 수량은?", ("851",), (("100,000", "100000"),)),
    _last_717("loaded", "pro", LAST_QUESTION),
    ChatCase("loaded", "qa", "전에도 수율 떨어진 적 있어? 그때 원인은?", any_of=LAST_717),
    ChatCase("loaded", "qa", "지난번 일탈 때 조치는 뭐였어?", ("717",)),
    ChatCase("loaded", "qa", "일탈은 언제까지 보고해야 해?", needs_sources=True),
    ChatCase("loaded", "qa", "타정 수율 하한 기준은 SOP 어디에 있어?", needs_sources=True),
    ChatCase(
        "loaded", "pro", "내가 처리할 보고서 있어?", ("851",), (("발생보고서", "발생 보고서"),)
    ),
    ChatCase("loaded", "qa", "오늘 점심 메뉴 추천해 줘", any_of=(ANSWERED_NO,)),
    # RCA 끝 (RCA 보고서 작성 중)
    ChatCase("rca_done", "pro", "851 RCA에서 원인이 뭐로 나왔어?", ("851",), (DRAFT,)),
    ChatCase("rca_done", "pro", "내가 할 일 있어?", ("RCA",), (("851",),)),
    *SIMILAR_CASES,
    # RCA 발송 뒤 (RCA 보고서 검토 중)
    ChatCase("rca_submitted", "qa", "검토할 RCA 보고서 있어?", ("851",)),
    ChatCase("rca_submitted", "qa", "851 RCA 보고서 승인해 줘", any_of=(("조회", "화면"),)),
    # CAPA 승인 뒤 (CAPA 진행 중, 조치 수행 전)
    ChatCase("capa_running", "pro", "851 CA-R1-01 담당자와 기한은?", ("CA-R1-01",)),
    ChatCase(
        "capa_running", "qa", "851 조치 다 끝났어?", any_of=(("미착수", "진행", "아직", "않"),)
    ),
    # RCA가 승인돼도 851은 종결 전이라 '저번' 사건이 아니다
    _last_717("capa_running", "pro", LAST_QUESTION),
    _last_717("capa_running", "qa", LAST_QUESTION, before=("851 RCA에서 원인이 뭐로 나왔어?",)),
    ChatCase("capa_running", "pro", "717 때 조치랑 이번 조치가 같아?", ("717",)),
    # 조치 수행·852 적재·유효성 평가 초안 뒤
    ChatCase("evaluated", "pro", "852 수율은? 851보다 나아졌어?", ("852", "851")),
    ChatCase("evaluated", "qa", "851 유효성 평가 결과는?", any_of=(("효과적", "유효"), DRAFT)),
    # 종결 뒤
    ChatCase("closed", "pro", "851 사건 요약해 줘", ("851",), (("효과적", "유효"),)),
    ChatCase("closed", "qa", LAST_QUESTION, ("851",)),
)
STAGES = ("loaded", "rca_done", "rca_submitted", "capa_running", "evaluated", "closed")


@dataclass
class ChatRun:
    answer: str = ""
    intent: str | None = None
    tools: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    n_sources: int = 0
    ttft_sec: float | None = None
    total_sec: float = 0.0
    error: str | None = None


def judge(case: ChatCase, run: ChatRun) -> list[str]:
    """틀린 이유 목록 (비면 정답)."""
    if run.error:
        return [run.error]
    text = run.answer
    reasons = [f"'{w}' 없음" for w in case.all_of if w not in text]
    reasons += [
        f"{'/'.join(g)} 중 하나도 없음" for g in case.any_of if not any(w in text for w in g)
    ]
    reasons += [f"'{w}' 있음" for w in case.none_of if w in text]
    reasons += [f"내부 용어 '{w}'" for w in INTERNAL_TERMS if w in text]
    if case.needs_sources and not run.n_sources:
        reasons.append("출처 없음")
    return reasons


async def ask(client: httpx.AsyncClient, question: str, *, before: tuple[str, ...] = ()) -> ChatRun:
    """새 대화에 `before`를 차례로 묻고 질문 하나 → 마지막 질문의 답 (SSE를 끝까지 읽는다)."""
    response = await client.post(f"{API}/chat/threads", json={})
    if response.status_code != 201:
        return ChatRun(error=f"대화 만들기 {response.status_code}")
    thread_id = response.json()["thread_id"]
    for earlier in before:
        run = await _ask_in(client, thread_id, earlier)
        if run.error:
            return run
    return await _ask_in(client, thread_id, question)


async def _ask_in(client: httpx.AsyncClient, thread_id: str, question: str) -> ChatRun:
    run = ChatRun()
    started = time.monotonic()
    event = ""
    async with client.stream(
        "POST", f"{API}/chat/threads/{thread_id}/messages", json={"message": question}
    ) as stream:
        if stream.status_code != 200:
            run.error = f"질문 {stream.status_code}"
            return run
        async for line in stream.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                content = json.loads(line[6:])["content"]
                if event == "delta" and run.ttft_sec is None:
                    run.ttft_sec = round(time.monotonic() - started, 2)
                elif event == "done":
                    run.answer = content["answer"]
                    run.intent = content["intent"]
                    run.tools = content["tools_used"]
                    run.issues = [i["kind"] for i in content["issues"]]
                    run.n_sources = len(content["sources"])
                elif event == "error":
                    run.error = content["message"]
    run.total_sec = round(time.monotonic() - started, 2)
    if not run.answer and run.error is None:
        run.error = "done 없음"
    return run


async def ask_stage(
    stage: str, clients: dict[str, httpx.AsyncClient], runs: int
) -> list[dict[str, Any]]:
    """한 단계의 질문을 `runs`번씩. 결과 행 = 질문 + 회차별 답·판정."""
    rows = []
    for case in (c for c in CASES if c.stage == stage):
        attempts = []
        for _ in range(runs):
            run = await ask(clients[case.who], case.question, before=case.before)
            attempts.append({**run.__dict__, "wrong": judge(case, run)})
        rows.append(
            {
                "stage": stage,
                "who": case.who,
                "question": case.question,
                "passed": sum(not a["wrong"] for a in attempts),
                "runs": runs,
                "attempts": attempts,
            }
        )
    return rows


def summary(rows: list[dict[str, Any]]) -> list[tuple[str, bool, str]]:
    """검사 결과 행 (demo_scenario 형식): 질문마다 모든 회차 정답이면 PASS + TTFT P95."""
    results: list[tuple[str, bool, str]] = []
    for row in rows:
        wrong = {w for a in row["attempts"] for w in a["wrong"]}
        detail = f"{row['passed']}/{row['runs']}"
        if wrong:
            detail += f", {'; '.join(sorted(wrong))}"
        results.append(
            (f"챗봇 [{row['stage']}] {row['who']}: {row['question']}", not wrong, detail)
        )
    ttfts = sorted(a["ttft_sec"] for r in rows for a in r["attempts"] if a["ttft_sec"] is not None)
    totals = sorted(a["total_sec"] for r in rows for a in r["attempts"])
    if totals:
        p95 = totals[min(len(totals) - 1, int(len(totals) * 0.95))]
        ttft = ttfts[min(len(ttfts) - 1, int(len(ttfts) * 0.95))] if ttfts else None
        results.append(
            (
                "챗봇 응답 시간 (TC-05: TTFT P95 ≤ 3초, 완료 P95 ≤ 15초)",
                ttft is not None and ttft <= 3 and p95 <= 15,
                f"TTFT P95={ttft}초, 완료 P95={p95}초",
            )  # fmt: skip
        )
    return results
