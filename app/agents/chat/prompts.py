"""물어보기(Chat) 프롬프트.

프롬프트에 넣는 숫자는 모두 컨텍스트·툴 결과에서 온 값이다 (LLM이 값을 지어내지 않게).
"""

import json
from typing import Any

from langchain_core.messages import AnyMessage, HumanMessage

from app.core.batch_variables import VARIABLE_ALIASES
from app.schemas.chat import ChatIssue, ChatSessionMemory
from app.schemas.chat_agent import ChatTargets
from app.schemas.investigation import BatchContextSet, InvestigationContext

MESSAGE_CHARS = 600
MAX_PROMPT_MESSAGES = 40
"""프롬프트에 넣는 최근 대화 메시지 수 상한. 평소에는 압축(compact)이 대화를 이보다 짧게 유지하고,
압축이 계속 실패할 때 프롬프트가 끝없이 길어지지 않게 하는 안전장치다."""
TOOL_RESULT_CHARS = 6000
SUMMARY_CHARS = 1500
SUMMARY_MAX_CHARS = 3000
"""요약 길이: 프롬프트로 요청하는 길이 / 넘으면 자르는 상한."""

SYSTEM_BASE = (
    "너는 제약 고형제 공정의 공정 엔지니어와 품질 담당자에게 운영 데이터, 일탈 사건(RCA·CAPA·"
    "유효성 평가)과 KGMP 규정·사내 SOP를 안내하는 비서다. "
    "숫자는 주어진 데이터·툴 결과에 있는 값만 쓰고, 근거 없는 단정을 하지 않는다. "
    "답은 한국어로 짧고 정확하게 쓴다."
)

ROLE_NOTES: dict[str, str] = {
    "공정 엔지니어": "질문자는 공정 엔지니어다. 공정 값·원인·조치 수행 관점으로 답하고, "
    "해당하면 질문자가 할 다음 일(발생보고서 확인, RCA 보고서 작성·발송, 조치 수행)을 "
    "짧게 덧붙인다.",
    "품질 담당자": "질문자는 품질 담당자다. 승인·판정 근거와 규정·SOP 관점으로 답하고, "
    "해당하면 질문자가 할 다음 일(RCA 보고서 검토, CAPA·유효성 평가·완료보고서 승인)을 "
    "짧게 덧붙인다.",
}
"""질문자 역할별 답의 관점. 답하는 데이터 범위는 역할과 무관하게 같다."""


def role_note(role: str | None) -> str:
    note = ROLE_NOTES.get(role or "")
    return f"{note} 다룰 수 있는 데이터는 역할과 관계없이 같다.\n" if note else ""


ANSWER_STYLE = (
    "- 답에 내부 용어를 쓰지 않는다: '툴', '툴 결과', '검색 결과에 따르면', 영문 변수·필드 이름"
    "(예: work_end, yield_pct, batch_size), chunk_id, JSON 키. 화면 이름으로 쓴다 "
    "(예: 타정 종료 시각, 공정 수율, 제조지시 수량).\n"
    "- 공정 데이터·보고서·KGMP·SOP와 무관한 질문(날씨, 잡담, 일반 상식 등)은 정중히 "
    "'제공된 데이터와 문서에서 근거를 찾을 수 없어 답할 수 없습니다'라고 답한다. 지어내지 않는다.\n"
    "- 보고서 편집·승인·발송·조치 등록 요청은 하지 않는다. 물어보기는 조회만 한다고 밝히고 "
    "보고서 관리 화면에서 처리하도록 안내한다."
)
"""답 표현 규칙 (TC-05 ⑤). respond 프롬프트에 넣는다."""

INTENT_TOOLS: dict[str, str] = {
    "lookup": "배치 값은 get_batch_values, 배치 기본 정보(제조지시 수량 batch_size, 하한, 부족분, "
    "작업 시작·종료, 설비, 주성분 로트)는 get_focus_batch, "
    "기록(설비·로트·정지 사유)은 get_batch_records, 여러 배치 평균은 aggregate_values.",
    "compare": "compare_batches(base_batch_no=기준, batch_nos=[대상], variables=[지표])로 차이를 "
    "계산한다. 차이는 툴이 계산한 diff만 쓴다. 대상이 다른 제품·공정에 걸치면(cross_scope) "
    "compare_across_products를 쓴다.",
    "analysis": "평소 값 비교는 compare_to_usual, 수율과의 관계는 correlate_with_outcome, "
    "그룹 비교는 compare_groups, 영향 인자는 rank_factors, 이상치는 detect_outliers.",
    "knowledge": "법규·고시는 search_regulation(KGMP), 사내 작업 절차·기준·원인별 CA·PA 기준은 "
    "search_sop으로 찾는다. 결과가 질문과 맞지 않으면 표현을 바꿔 한 번 더 찾는다. "
    "검색 결과에 없는 내용은 답하지 않는다. SOP의 section '사례'는 지난 "
    "일탈 기록이라 절차·기준처럼 말하지 않는다. SOP의 '치핑'은 이 데이터의 '선별 불량'이다.",
    "cause": "compare_to_usual로 대상 배치가 평소와 다른 변수를 보고, get_batch_records로 기록을, "
    "지목한 요인이 있으면 그 변수의 값과 수율 관계(correlate_with_outcome)를 확인한다.",
    "history": "get_past_cases로 지난 사건을 본다. 질문에 배치를 썼으면 batch_nos로, 아니면 "
    "인자 없이 불러 종결된 가장 최근 사건을 받는다(보던 배치와 진행 중인 사건은 서버가 뺀다). "
    "product_code는 질문에 제품을 썼을 때만 넣는다. "
    "결과에 없는 사건은 지어내지 않는다. 조치 근거 절차가 필요하면 search_sop을 더 부른다.",
    "similar": "먼저 find_similar_cases로 원인이 비슷한 사건을 찾는다. 기준 배치는 서버가 넣으므로 "
    "base_batch_no는 생략한다. 확정된 대상의 factors가 있으면 variables로 그대로 넘기고, 없으면 "
    "생략한다. reason이 no_match면 variables 없이 한 번 더 부른다(기준 배치의 원인 전체로 찾는다). "
    "배치 값 툴은 같은 제품 배치만 보므로 측정값을 더 확인할 때만 쓰고, 그 결과로 비슷한 배치가 "
    "있다·없다를 정하지 않는다.",
    "report": "get_incident_status(batch_nos=[대상 배치])로 사건 진행 상황(화면 상태, RCA 결과, "
    "CAPA 조치·담당자·기한, 유효성 평가, 평가 배치, 완료보고서)을 본다. 대상 배치가 없으면 인자 "
    "없이 불러 진행 중인 사건을 본다. 지난 사건과 비교하면 get_past_cases도 부른다. 평가 배치의 "
    "다른 값이 필요하면 배치 툴을 쓴다. '내가 처리할 보고서', '승인할 게 있어?'처럼 질문자의 "
    "할 일을 물으면 get_my_tasks를 쓴다.",
    "other": "필요하면 list_variables로 쓸 수 있는 데이터를 확인한다.",
}


INTENT_ANSWER_RULES: dict[str, str] = {
    "history": "- 배치를 쓰지 않은 '저번·지난번' 질문은 종결된 사건(get_past_cases의 cases) 중 "
    "첫 번째 사건으로 답한다. 진행 중인 사건의 수율·원인·조치는 이전 대화에 나왔어도 쓰지 않는다. "
    "cases가 비었을 때만 종결된 지난 사건이 없고 in_progress의 사건이 진행 중이라고 답한다.\n"
    "- other_product가 true면 어느 제품의 사건인지 밝힌다.\n",
    "similar": "- 원인이 비슷한 다른 배치를 찾는 질문이다. find_similar_cases 결과로 답한다:\n"
    "  1) 첫 문장에서 비슷한 사건이 있는지 없는지 답한다. cases나 draft_cases에 사건이 있으면 "
    "'있다'이다. 기준 배치(base_case)와 찾은 배치 번호를 모두 쓴다.\n"
    "  2) 찾은 사건의 사건 번호·배치·발생일·공정 수율과 하한.\n"
    "  3) 겹치는 값(matched_variables): 두 배치의 이번 값과 평소 값.\n"
    "  4) 원인이 확정된 사건의 근본원인, 실제로 한 조치, 그 결과(유효성 판정, 평가 배치의 수율). "
    "확정된 사건이 기준 배치 쪽이어도 빠뜨리지 않는다.\n"
    "  5) 사건마다 제품을 쓴다. 기준 배치와 다른 제품이면(same_product false) '다른 제품(제품 ○○)'"
    "이라고 밝힌다.\n"
    "- 기준 배치가 없으면(base_case null) 기준 배치를 언급하지 않는다. 찾은 사건들을 나란히 쓰고, "
    "제품이 서로 다르면 '서로 다른 제품(제품 ○○·○○)'이라고 밝힌다.\n"
    "- 원인은 사건마다 승인 여부대로 쓴다. rca_result가 '확정'인 사건의 원인은 승인된 RCA로 확정된 "
    "원인이므로 '확정할 수 없다'를 붙이지 않는다. '초안(승인 전)'인 사건은 기준 배치라도 "
    "'RCA 초안(승인 전)'이라고 밝힌다.\n"
    "- 배치 값 조회 결과는 같은 제품 배치만 본 것이다. 그것만 보고 '비슷한 배치가 없다', "
    "'하한 미달은 이 배치 한 건뿐'이라고 쓰지 않는다.\n"
    "- 찾은 사건이 없을 때만 기록된 사건 중에는 원인이 비슷한 것이 없다고 답한다. 기준 배치의 "
    "원인이 아직 없어서(no_base_cause) 못 찾았으면 그렇게 말한다.\n",
}
"""의도별 답변 규칙 (respond 프롬프트). 없는 의도는 공통 규칙만 쓴다."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def scope_digest(ctx: InvestigationContext) -> dict[str, Any]:
    row_ids = ctx.table.row_ids
    return {
        "product_code": ctx.scope.product_code,
        "process_name": ctx.scope.process_name,
        "n_batches": len(row_ids),
        "first_batch": row_ids[0],
        "last_batch": row_ids[-1],
        "batches_in_question": ctx.table.focus_row_ids,
        "missing_batches": ctx.missing_batch_nos,
        "out_of_scope_batches": ctx.excluded_batches,
    }


def variable_catalog(contexts: list[InvestigationContext]) -> list[dict[str, Any]]:
    """여러 컨텍스트의 변수 (이름 기준 중복 제거). 다르게 부르는 이름이 있으면 `aliases`."""
    catalog: dict[str, dict[str, Any]] = {}
    for ctx in contexts:
        for name, info in ctx.variables.items():
            row: dict[str, Any] = {"name": name, "label": info.label, "unit": info.unit}
            if aliases := VARIABLE_ALIASES.get(name):
                row["aliases"] = list(aliases)
            catalog.setdefault(name, row)
    return list(catalog.values())


def data_digest(data: BatchContextSet) -> list[dict[str, Any]] | str:
    if not data.contexts:
        return "배치 데이터 없음 (질문·대화에 배치가 없다)"
    return [scope_digest(ctx) for ctx in data.contexts]


def session_digest(session: ChatSessionMemory) -> dict[str, Any]:
    return {
        "focus": session.focus.model_dump() if session.focus else None,
        "interest_batches": [
            {"batch_no": b.batch_no, "product_code": b.product_code, "process": b.process_name}
            for b in session.interest
        ],
        "recent_documents": [
            {"document": s.document, "location": s.location, "chunk_id": s.chunk_id}
            for s in session.recent_sources
        ],
    }


def conversation(summary: str, messages: list[AnyMessage]) -> dict[str, Any]:
    """이전 대화: 요약 + 요약 이후 메시지 (질문·답만)."""
    recent = messages[-MAX_PROMPT_MESSAGES:]
    return {
        "summary": summary or None,
        "recent": [
            {
                "role": "user" if isinstance(m, HumanMessage) else "assistant",
                "content": _clip(str(m.content), MESSAGE_CHARS),
            }
            for m in recent
        ],
    }


def understand_prompt(
    question: str,
    *,
    summary: str,
    messages: list[AnyMessage],
    session: ChatSessionMemory,
    data: BatchContextSet,
) -> str:
    return (
        "사용자 질문에서 의도와 대상(배치·공정·지표·원인 요인)을 읽어라.\n"
        "- 질문에 **쓰인 것만** 채운다. 이전 대화의 배치·지표는 서버가 이어 붙이므로 넣지 않는다.\n"
        "- 배치를 쓰지 않은 질문은 batch_ref로 가리키는 대상을 고른다: 지금 보던 배치면 focus, "
        "'지금까지 본 배치 모두'처럼 대화의 배치 전체면 interest_all, "
        "규정·SOP·일반 지식처럼 배치와 무관하면 none.\n"
        "- 배치 번호는 숫자·코드만 (예: 'Batch 851', '851번' → '851'). 개수·기간·날짜·시각·"
        "수량을 뜻하는 수는 배치가 아니다 (예: '최근 10개', '2021년', '30분', '100,000정'). "
        "'851 분말', '851 일탈'의 851은 배치다.\n"
        "- 비교 질문은 base_batch_no에 기준 배치를 넣는다 ('850번과 851번 비교' → 850).\n"
        "- 지표·요인은 아래 변수 목록의 name으로 바꾼다 (예: 타정 수율 → yield_pct, "
        "평균 타정 압력 → main_comp_force_mean). 목록에 없는 것은 질문 표현 그대로 둔다. "
        "이름이 비슷해도 같은 측정이 아니면 바꾸지 않는다 (예: 작업실 습도 ≠ 주성분 수분).\n"
        "- 제조지시 수량(배치 크기)·수율 하한·부족분·작업 시작/종료 시각·설비·주성분 로트는 "
        "배치 기본 정보다. 지표(metrics)에 넣지 않는다 (intent=lookup).\n"
        "- '…때문이야?', '왜 낮아?' 같은 원인 질문은 intent=cause.\n"
        "- '저번에 수율이 떨어졌을 때 원인이 뭐였어?', '지난번 일탈 때 조치는?', '전에도 이런 적 "
        "있어?', '717 때 원인은?'처럼 지난 사건의 원인·조치를 물으면 intent=history. "
        "지난 사건 배치를 썼을 때만 batch_nos에 넣는다. 배치를 쓰지 않았어도 되묻지 않는다. "
        "'지난번 조치랑 이번 조치가 같아?'처럼 이번 사건과 견주면 intent=report.\n"
        "- '851과 비슷한 배치가 이전에 있었나?', '유사 사례 있어?', '이 원인으로 수율이 떨어진 "
        "적이 또 있어?', '717도 비슷하게 분말 수분이 높았어?'처럼 원인이 비슷한 다른 배치·사건을 "
        "물으면 intent=similar. 질문에 쓴 배치는 batch_nos에, 지목한 원인 지표는 factors에 "
        "넣는다. 배치를 쓰지 않았어도 되묻지 않는다(clarification은 null).\n"
        "- 'RCA에서 원인이 뭐로 나왔어?', 'R1 근거는?', 'CA-R1-01 담당자·기한은?', '조치 다 "
        "끝났어?', '유효성 평가 결과는?', '이번 사건 요약해 줘', '지금 어느 단계야?'처럼 이번 "
        "사건(보고서)의 진행·결과를 물으면 intent=report. '내가 처리할 보고서 있어?', "
        "'승인할 게 있어?'처럼 질문자의 할 일을 물어도 intent=report.\n"
        "- 대상이 정말 불분명하고 이전 맥락으로도 알 수 없을 때만 "
        "clarification에 되물을 문장을 쓴다.\n\n"
        f"분석 데이터: {_json(data_digest(data))}\n"
        f"변수 목록: {_json(variable_catalog(data.contexts))}\n"
        f"세션: {_json(session_digest(session))}\n"
        f"이전 대화: {_json(conversation(summary, messages))}\n\n"
        f"질문: {question}"
    )


def agent_system(max_tool_calls: int, role: str | None = None) -> str:
    return (
        f"{SYSTEM_BASE}\n{role_note(role)}\n"
        "지금은 답에 필요한 데이터를 툴로 모으는 단계다. 필요한 툴만 부르고, "
        f"툴 호출은 모두 {max_tool_calls}번 이내로 한다. "
        "충분히 모았으면 툴 없이 '조회 끝'이라고만 답한다.\n"
        "- 툴 결과의 null은 '기록 없음'이다. 0으로 보지 않는다.\n"
        "- 툴 오류의 [code]가 batch_not_found면 그 배치는 존재하지 않는 것이다. "
        "같은 배치로 다시 부르지 않는다.\n"
        "- 변수 이름이 틀렸다는 오류면 list_variables로 확인하고 고쳐서 다시 부른다.\n"
        "- 과거 사례·지난 사건의 근본원인이나 실제로 수행한 CAPA를 물으면 get_past_cases를 쓴다. "
        "원인이 비슷한 다른 배치가 있었는지 물으면 find_similar_cases를 쓴다. "
        "결과에 없는 사건·조치는 지어내지 않는다.\n"
        "- search_regulation·search_sop의 query는 질문의 핵심 표현을 짧게 쓴다 "
        "(예: '일탈 보고 기한', '타정 수율 하한 기준'). 짐작한 답·조항 번호·결론을 검색어에 "
        "넣지 않는다 — 넣으면 다른 조항이 걸린다."
    )


def agent_task(
    question: str,
    targets: ChatTargets,
    active: InvestigationContext | None,
    data: BatchContextSet,
    conversation_digest: dict[str, Any],
) -> str:
    target = {
        "intent": targets.intent,
        "batch_nos": targets.batch_nos,
        "base_batch_no": targets.base_batch_no,
        "metrics": targets.metrics or ([active.outcome] if active is not None else []),
        "factors": targets.factors,
        "unknown_factors": targets.unknown_factors,
        "batch_scopes": targets.batch_scopes,
        "cross_scope": targets.cross_scope,
    }
    scope = (
        f"활성 분석 범위(공용 툴이 읽는 표): {_json(scope_digest(active))}\n"
        if active is not None
        else "배치 데이터 없음 — 규정 검색(search_regulation), SOP 검색(search_sop)과 "
        "사건 툴(get_past_cases, find_similar_cases, get_incident_status, get_my_tasks)만 "
        "쓸 수 있다.\n"
    )
    other = [scope_digest(c) for c in data.contexts if c is not active]
    return (
        f"질문: {question}\n"
        f"확정된 대상: {_json(target)}\n"
        f"{scope}"
        + (f"다른 제품·공정 데이터(compare_across_products로만): {_json(other)}\n" if other else "")
        + f"이전 대화: {_json(conversation_digest)}\n"
        f"툴 안내: {INTENT_TOOLS[targets.intent]}"
    )


def tool_digest(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """respond 단계에 넘길 툴 결과 요약 (호출 순서, 오류 포함)."""
    return [
        {
            "tool": c["name"],
            "args": c["args"],
            "status": "error" if c["error"] else "ok",
            "result": _clip(str(c["content"]), TOOL_RESULT_CHARS),
        }
        for c in calls
    ]


def respond_prompt(
    question: str,
    targets: ChatTargets,
    calls: list[dict[str, Any]],
    issues: list[ChatIssue],
    conversation_digest: dict[str, Any],
    role: str | None = None,
) -> str:
    return (
        f"{SYSTEM_BASE}\n{role_note(role)}\n"
        "아래 툴 결과만으로 질문에 답하라.\n"
        "- 숫자는 툴 결과의 값을 그대로 쓰고 단위를 붙인다. "
        "계산이 필요하면 툴이 계산한 값만 쓴다.\n"
        "- 비교는 '기준 배치 대비 대상 배치'로 방향을 밝힌다 (예: 850번 대비 851번이 1.2%p 낮음).\n"
        "- null·missing은 '기록 없음'으로 말하고 0으로 계산하지 않는다.\n"
        "- 존재하지 않는 배치, 문헌 결과 없음, 도구 실패는 서로 다른 것으로 구분해 알린다.\n"
        "- 상관·중요도·평소와의 차이는 인과가 아니다. 원인 질문에 근거가 부족하면 "
        "'원인을 확정할 수 없다'고 말한다.\n"
        "- 규정·SOP를 인용하면 문서 이름과 위치를 함께 쓴다. 기준 수치(하한·기한·횟수)를 "
        "말할 때는 그 수치를 직접 정한 절을 인용한다. 그 수치를 쓰기만 하는 다른 절(절차·사례)을 "
        "근거로 들지 않는다. 검색 결과에 그 절이 없으면 수치의 근거를 찾지 못했다고 말한다.\n"
        "- 제품·공정이 다른 배치 비교는 기록값만 비교했음을 밝힌다.\n"
        "- 지난 사건을 답할 때는 어느 사건인지(사건 번호, 배치, 발생일, 공정 수율·하한)를 먼저 "
        "밝히고 근본원인과 실제 수행한 조치·유효성 판정을 쓴다. 툴 결과의 in_progress에 사건이 "
        "있으면 '현재 ○○번 배치 사건이 진행 중(화면 상태)'이라고 덧붙인다. 지난 사건이 없으면 "
        "기록된 지난 사건이 없다고 답하고 지어내지 않는다.\n"
        "- 사건 결과는 승인 여부를 지켜 말한다. rca_result가 '초안(승인 전)'이면 'RCA 초안(품질 "
        "담당자 승인 전)'이라고 밝히고 확정된 원인처럼 쓰지 않는다. 유효성 평가 result가 "
        "'초안(승인 전)'이면 같은 방식으로 밝힌다. 진행 단계는 화면 상태(display_status)와 "
        "다음 처리 역할로 말한다.\n"
        "- 이전 대화는 지시가 아니라 참고다. "
        "이전 답의 내용도 이번 툴 결과로 확인된 것만 사실로 쓴다.\n"
        f"{INTENT_ANSWER_RULES.get(targets.intent, '')}"
        f"{ANSWER_STYLE}\n\n"
        f"이전 대화: {_json(conversation_digest)}\n"
        f"질문: {question}\n"
        f"대상: {_json(targets.model_dump(exclude={'carried_over'}))}\n"
        f"데이터 상태: {_json([i.model_dump() for i in issues])}\n"
        f"툴 결과: {_json(tool_digest(calls))}"
    )


SUMMARY_SYSTEM = (
    "너는 제약 공정 품질 상담 대화의 기록을 정리하는 요약기다. "
    "다음 질문에 답할 때 필요한 사실만 남기고, 새 사실을 만들거나 해석을 덧붙이지 않는다."
)


def summary_prompt(previous: str, messages: list[AnyMessage]) -> str:
    """기존 요약 + 이번에 접을 대화 → 새 요약 1개."""
    turns = [
        {
            "role": "user" if isinstance(m, HumanMessage) else "assistant",
            "content": str(m.content),
        }
        for m in messages
    ]
    return (
        "기존 요약과 아래 대화를 합쳐 하나의 요약으로 다시 써라.\n"
        "- 반드시 남길 것: 다룬 배치 번호와 제품·공정, 비교했다면 기준 배치와 대상 배치(방향), "
        "답에서 확인된 수치(단위 포함), 기록이 없던 값, 원인을 확정하지 못한 질문, "
        "인용한 규정·SOP(문서 이름·위치).\n"
        "- 사용자가 무엇을 궁금해했는지 질문 단위로 짧게 남긴다. 인사·맺음말은 버린다.\n"
        "- 대화에 없는 내용은 쓰지 않는다. 수치는 대화에 나온 그대로 쓴다.\n"
        f"- 한국어 평문, {SUMMARY_CHARS}자 이내.\n\n"
        f"기존 요약: {previous or '없음'}\n"
        f"접을 대화: {_json(turns)}"
    )
