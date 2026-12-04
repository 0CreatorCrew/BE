"""물어보기(Chat) 프롬프트.

프롬프트에 넣는 숫자는 모두 컨텍스트·툴 결과에서 온 값이다 (LLM이 값을 지어내지 않게).
"""

import json
from typing import Any

from app.schemas.chat import ChatContext, ChatIssue, ChatTurn
from app.schemas.chat_agent import ChatTargets
from app.schemas.investigation import InvestigationContext

HISTORY_CHARS = 400
TOOL_RESULT_CHARS = 6000

SYSTEM_BASE = (
    "너는 제약 고형제 공정의 운영 데이터와 KGMP 규정을 안내하는 품질 엔지니어 비서다. "
    "숫자는 주어진 데이터·툴 결과에 있는 값만 쓰고, 근거 없는 단정을 하지 않는다. "
    "답은 한국어로 짧고 정확하게 쓴다."
)

INTENT_TOOLS: dict[str, str] = {
    "lookup": "배치 값은 get_batch_values, 배치 기본 정보는 get_focus_batch, "
    "기록(설비·로트·정지 사유)은 get_batch_records, 여러 배치 평균은 aggregate_values.",
    "compare": "compare_batches(base_batch_no=기준, batch_nos=[대상], variables=[지표])로 차이를 "
    "계산한다. 차이는 툴이 계산한 diff만 쓴다.",
    "analysis": "평소 값 비교는 compare_to_usual, 수율과의 관계는 correlate_with_outcome, "
    "그룹 비교는 compare_groups, 영향 인자는 rank_factors, 이상치는 detect_outliers.",
    "knowledge": "search_regulation으로 KGMP 조항을 찾는다. 검색 결과에 없는 내용은 답하지 않는다.",
    "cause": "compare_to_usual로 대상 배치가 평소와 다른 변수를 보고, get_batch_records로 기록을, "
    "지목한 요인이 있으면 그 변수의 값과 수율 관계(correlate_with_outcome)를 확인한다.",
    "other": "필요하면 list_variables로 쓸 수 있는 데이터를 확인한다.",
}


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


def variable_catalog(ctx: InvestigationContext) -> list[dict[str, Any]]:
    return [
        {"name": name, "label": info.label, "unit": info.unit}
        for name, info in ctx.variables.items()
    ]


def _history(history: list[ChatTurn]) -> list[dict[str, str]]:
    return [{"role": t.role, "content": _clip(t.content, HISTORY_CHARS)} for t in history]


def understand_prompt(
    question: str,
    history: list[ChatTurn],
    prior: ChatContext | None,
    ctx: InvestigationContext,
) -> str:
    return (
        "사용자 질문에서 의도와 대상(배치·공정·지표·원인 요인)을 읽어라.\n"
        "- 질문에 **쓰인 것만** 채운다. 이전 대화의 배치·지표는 서버가 이어 붙이므로 넣지 않는다.\n"
        "- 배치 번호는 숫자·코드만 (예: 'Batch 851', '851번' → '851').\n"
        "- 비교 질문은 base_batch_no에 기준 배치를 넣는다 ('850번과 851번 비교' → 850).\n"
        "- 지표·요인은 아래 변수 목록의 name으로 바꾼다 (예: 타정 수율 → yield_pct, "
        "평균 타정 압력 → main_comp_force_mean). 목록에 없는 것은 질문 표현 그대로 둔다. "
        "이름이 비슷해도 같은 측정이 아니면 바꾸지 않는다 (예: 작업실 습도 ≠ 주성분 수분).\n"
        "- '…때문이야?', '왜 낮아?' 같은 원인 질문은 intent=cause.\n"
        "- 대상이 정말 불분명하고 이전 맥락으로도 알 수 없을 때만 "
        "clarification에 되물을 문장을 쓴다.\n\n"
        f"분석 범위: {_json(scope_digest(ctx))}\n"
        f"변수 목록: {_json(variable_catalog(ctx))}\n"
        f"이전 대화 맥락: {_json(prior.model_dump() if prior else None)}\n"
        f"최근 대화: {_json(_history(history))}\n\n"
        f"질문: {question}"
    )


def agent_system(max_tool_calls: int) -> str:
    return (
        f"{SYSTEM_BASE}\n\n"
        "지금은 답에 필요한 데이터를 툴로 모으는 단계다. 필요한 툴만 부르고, "
        f"툴 호출은 모두 {max_tool_calls}번 이내로 한다. "
        "충분히 모았으면 툴 없이 '조회 끝'이라고만 답한다.\n"
        "- 툴 결과의 null은 '기록 없음'이다. 0으로 보지 않는다.\n"
        "- 툴 오류의 [code]가 batch_not_found면 그 배치는 존재하지 않는 것이다. "
        "같은 배치로 다시 부르지 않는다.\n"
        "- 변수 이름이 틀렸다는 오류면 list_variables로 확인하고 고쳐서 다시 부른다."
    )


def agent_task(question: str, targets: ChatTargets, ctx: InvestigationContext) -> str:
    target = {
        "intent": targets.intent,
        "batch_nos": targets.batch_nos,
        "base_batch_no": targets.base_batch_no,
        "metrics": targets.metrics or [ctx.outcome],
        "factors": targets.factors,
        "unknown_factors": targets.unknown_factors,
    }
    return (
        f"질문: {question}\n"
        f"확정된 대상: {_json(target)}\n"
        f"분석 범위: {_json(scope_digest(ctx))}\n"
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
) -> str:
    return (
        f"{SYSTEM_BASE}\n\n"
        "아래 툴 결과만으로 질문에 답하라.\n"
        "- 숫자는 툴 결과의 값을 그대로 쓰고 단위를 붙인다. "
        "계산이 필요하면 툴이 계산한 값만 쓴다.\n"
        "- 비교는 '기준 배치 대비 대상 배치'로 방향을 밝힌다 (예: 850번 대비 851번이 1.2%p 낮음).\n"
        "- null·missing은 '기록 없음'으로 말하고 0으로 계산하지 않는다.\n"
        "- 존재하지 않는 배치, 문헌 결과 없음, 도구 실패는 서로 다른 것으로 구분해 알린다.\n"
        "- 상관·중요도·평소와의 차이는 인과가 아니다. 원인 질문에 근거가 부족하면 "
        "'원인을 확정할 수 없다'고 말한다.\n"
        "- 규정을 인용하면 문서 이름과 위치를 함께 쓴다.\n\n"
        f"질문: {question}\n"
        f"대상: {_json(targets.model_dump(exclude={'carried_over'}))}\n"
        f"데이터 상태: {_json([i.model_dump() for i in issues])}\n"
        f"툴 결과: {_json(tool_digest(calls))}"
    )
