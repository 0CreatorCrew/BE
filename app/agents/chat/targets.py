"""질문 이해(`ChatPlan`) + 세션 → 확정 대상·경로, 그리고 턴이 끝난 뒤의 세션 갱신. 결정적 순수 함수.

대상 규칙 (`resolve_targets`)
- 질문에 배치를 명시하면 그것을 쓴다.
- 명시가 없으면 `plan.batch_ref`:
  - `focus`(기본): 지금 보던 배치와 비교 기준(방향)을 이어받는다. 단 규정·일반 지식 질문
    (intent knowledge/other)은 배치 없이 답한다 — 세션의 focus·관심 배치는 그대로 남는다.
  - `interest_all`: 대화에서 다룬 배치 전체 (최근 것부터 최대 10개).
  - `none`: 배치 없음.
  이전 질문이 비교였고 이번 질문이 대상 없이 지표만 바꾸면("그럼 평균 타정 압력은?")
  비교를 이어간다.
- 지표도 질문에 있으면 그것, 없으면 이어받은 focus의 지표.
- 배치 상태: 데이터에 있음 / DB에 없음(`batch_not_found`) / 다루지 못함(`batch_out_of_scope`) /
  질문에서 번호를 읽지 못해 확인 못 함(`batch_unchecked`).
- 여러 제품·공정: 대상이 든 컨텍스트를 이번 턴의 활성 컨텍스트로 고른다
  (기준 배치 → 대상이 많은 쪽).
  대상이 둘 이상의 그룹에 걸치면 `cross_scope`.
- 지난 사건 질문(intent history: '저번에 수율이 떨어졌을 때 원인')은 배치 데이터 없이 사건 툴로
  답한다. 질문에 쓴 배치가 있으면 그 배치의 사건, 없으면 **종결된** 가장 최근 사건이고
  (`past_only`) 지금 보던 배치(focus)의 사건은 뺀다(`case_exclude`). 되묻지 않는다.
  세션의 focus·관심 배치는 바꾸지 않는다.
- 비슷한 사건 질문(intent similar: '851과 비슷한 배치가 이전에 있었나?')의 배치는 찾을 사건이
  아니라 **기준 배치**다. 질문의 배치 → 없으면 보던 배치 (`case_exclude` = 기준 배치, 사건 툴이
  이 배치를 기준으로 찾는다). 보던 배치는 견줄 대상으로 함께 넘긴다. 기준이 없어도 지목한
  원인 지표가 있으면 그것으로 찾고, 둘 다 없으면 지난 사건 질문(history)으로 답한다.
- 사건 진행 질문(intent report: 'RCA 결과는?', '조치 다 끝났어?')은 배치 데이터가 없어도
  사건 툴로 답한다. 배치는 질문의 것 → 없으면 보던 배치. 배치 상태 issue를 만들지 않는다
  (사건 툴이 사건 유무를 알려 준다).
- 경로 `direct`: LLM 없이 정해진 문장 (확인 질문, 대상 배치가 모두 없음,
  데이터가 필요한데 범위를 모름, 원인 질문인데 지목한 요인이 분석 데이터에 하나도 없음).
  그 밖은 `agent`(툴 루프).

세션 규칙 (`update_session`)
- 이번에 다룬 배치는 관심 배치에 추가·갱신 (최대 `MAX_INTEREST_BATCHES`, 오래 안 본 것부터 뺀다).
- focus는 배치를 다룬 턴에만 바뀐다. 지식 질문·지난 사건 질문·확인 질문 턴은 이전 focus를
  유지한다. 비슷한 사건 질문은 보던 배치가 있으면 유지하고, 없으면 기준 배치를 보던 배치로 둔다
  (다음 질문 '717도 분말 수분이 높았어?'가 이어지게).
"""

import re
from collections import Counter

from pydantic import BaseModel

from app.agents.chat.state import ChatRoute
from app.agents.tools import analysis
from app.agents.tools.lookup import normalize_batch_no
from app.core.exceptions import StatsInputError
from app.schemas.chat import (
    MAX_CONTEXT_BATCHES,
    MAX_RECENT_SOURCES,
    ChatComparison,
    ChatFocus,
    ChatIntent,
    ChatIssue,
    ChatSessionMemory,
    ChatSource,
    InterestBatch,
)
from app.schemas.chat_agent import ChatPlan, ChatTargets
from app.schemas.investigation import BatchContextSet, InvestigationContext

MAX_INTEREST_BATCHES = 20
BATCHLESS_INTENTS: frozenset[ChatIntent] = frozenset({"knowledge", "history", "other"})
SESSION_KEEPING_INTENTS: frozenset[ChatIntent] = frozenset({"history"})
"""배치를 말해도 세션 대상(focus·관심 배치)을 바꾸지 않는 의도. 지난 사건 717을 물은 뒤에도
'그럼 수분은?'은 보던 배치(851)를 가리켜야 한다."""

_PAST_WORDS = re.compile(
    r"저번|지난\s*번|지난\s*사건|지난\s*일탈|예전|전에도|이전에|과거\s*(?:사건|일탈|사례)"
)
"""지난 사건을 가리키는 표현. understand가 cause로 읽어도 지난 사건 질문으로 바로잡는다."""
_SAME_CAUSE_WORDS = re.compile(r"(?:이|그|같은|동일한?)\s*(?:원인|이유|현상|문제)")
"""지금 보는 원인을 기준으로 묻는 표현 ('이 원인으로 전에도 떨어진 적 있어?' → 비슷한 사건)."""
_YIELD_NAMES = frozenset({"yield_pct", "수율", "공정 수율", "타정 수율"})
_SIMILAR_WORDS = re.compile(r"비슷|유사")
_CASE_WORDS = re.compile(r"배치|사례|사건|일탈|(?:적|일)이?\s*있")
SIMILAR_HINT_INTENTS: frozenset[ChatIntent] = frozenset(
    {"lookup", "compare", "analysis", "cause", "history"}
)
"""'비슷한 배치·사건' 표현이 있으면 similar로 바로잡는 의도. 규정·진행·그 밖의 질문은 그대로."""
DATA_INTENTS: frozenset[ChatIntent] = frozenset({"lookup", "compare", "analysis", "cause"})

NEEDS_BATCH_PROMPT = "어느 배치를 볼까요? 배치 번호를 알려 주세요. (예: 851번)"
NEEDS_COMPARE_PROMPT = "비교할 배치 번호를 알려 주세요. (예: 850번과 851번)"
NEEDS_SCOPE_PROMPT = (
    "어느 배치(제품) 기준으로 볼까요? 배치 번호를 하나 알려 주시면 "
    "그 제품·공정의 최근 배치로 계산합니다."
)


class Resolution(BaseModel):
    targets: ChatTargets
    active: InvestigationContext | None = None
    issues: list[ChatIssue] = []
    route: ChatRoute = "agent"
    needs_clarification: bool = False
    direct_answer: str | None = None
    case_exclude: list[str] = []
    past_only: bool = False


FOCUS_FIELDS: frozenset[str] = frozenset(
    "".join(name.split()).lower()
    for name in (
        "batch_size",
        "제조지시 수량",
        "지시 수량",
        "제조 수량",
        "배치 크기",
        "배치 수량",
        "배치 사이즈",
        "yield_lower_limit",
        "수율 하한",
        "하한",
        "shortfall_pct",
        "부족분",
        "work_start",
        "work_end",
        "작업 시작",
        "작업 종료",
        "작업 시각",
        "타정 시작",
        "타정 종료",
        "equipment_name",
        "설비",
        "material_lots",
        "주성분 로트",
    )
)
"""분석 변수가 아니라 배치 기본 정보(`get_focus_batch`)인 값. 지표로 읽혀도 '분석 데이터에 없는
지표'(unknown_metric)로 알리지 않는다 — 그렇게 알리면 답이 '기록 없음'이 된다 (TC-05 ②)."""


def is_focus_field(name: str) -> bool:
    return "".join(name.split()).lower() in FOCUS_FIELDS


def _batches_text(batches: list[str]) -> str:
    return ", ".join(f"{b}번" for b in batches)


def scope_label(ctx: InvestigationContext) -> str:
    return f"{ctx.scope.product_code} · {ctx.scope.process_name}"


def _resolve_variables(
    ctx: InvestigationContext | None, names: list[str]
) -> tuple[list[str], list[str]]:
    """(표의 변수 이름, 해석 못 한 원래 표현). 컨텍스트가 없으면 전부 해석 못 함."""
    resolved: list[str] = []
    unknown: list[str] = []
    for name in dict.fromkeys(n.strip() for n in names if n.strip()):
        if ctx is None:
            unknown.append(name)
            continue
        try:
            resolved.append(analysis.resolve_variable_name(ctx, name))
        except StatsInputError:
            unknown.append(name)
    return list(dict.fromkeys(resolved)), unknown


def _classify_batches(
    data: BatchContextSet, requested: list[str]
) -> tuple[list[str], list[ChatIssue]]:
    """(데이터에 있는 배치, 상태 issue). 없는 배치·다루지 못하는 배치·확인 못 한 배치를 구별한다."""
    valid = [b for b in requested if data.context_of(b) is not None]
    issues: list[ChatIssue] = []
    not_found = [b for b in requested if b not in valid and b in data.missing_batch_nos]
    if not_found:
        issues.append(
            ChatIssue(
                kind="batch_not_found",
                message=f"{_batches_text(not_found)} 배치는 제조 기록에 없습니다.",
                batches=not_found,
            )
        )
    for batch in requested:
        if batch in valid or batch in not_found:
            continue
        if batch in data.excluded_batches:
            issues.append(
                ChatIssue(
                    kind="batch_out_of_scope",
                    message=f"{batch}번 배치는 다룰 수 없습니다 ({data.excluded_batches[batch]}).",
                    batches=[batch],
                )
            )
        else:
            issues.append(
                ChatIssue(
                    kind="batch_unchecked",
                    message=f"{batch}번 배치를 확인하지 못했습니다. "
                    "배치 번호를 정확히 적어 주세요.",
                    batches=[batch],
                )
            )
    return valid, issues


def _pick_active(
    data: BatchContextSet, valid: list[str], base: str | None
) -> InvestigationContext | None:
    if base is not None and (ctx := data.context_of(base)) is not None:
        return ctx
    if valid:
        counts = Counter(id(data.context_of(b)) for b in valid)
        best = counts.most_common(1)[0][0]
        return next(c for c in data.contexts if id(c) == best)
    return data.contexts[0] if data.contexts else None


def _recent_interest(session: ChatSessionMemory) -> list[str]:
    """관심 배치 중 최근에 다룬 것부터 최대 MAX_CONTEXT_BATCHES개 (언급 순서 유지)."""
    recent = sorted(session.interest, key=lambda b: b.last_turn, reverse=True)
    keep = {b.batch_no for b in recent[:MAX_CONTEXT_BATCHES]}
    return [b.batch_no for b in session.interest if b.batch_no in keep]


def _undetermined_answer(batches: list[str], factors: list[str]) -> str:
    factor = "·".join(factors)
    subject = f"{_batches_text(batches)} 배치" if batches else "이 배치"
    return (
        f"{subject}의 분석 데이터에는 {factor} 기록이 없어, 수율이 {factor} 때문에 낮았는지 "
        "확정할 수 없습니다. 셋업 시간·정지 시간·원료 시험값처럼 기록이 있는 항목으로 "
        "원인을 살펴볼 수 있습니다."
    )


def apply_history_hint(plan: ChatPlan, question: str) -> ChatPlan:
    """배치를 쓰지 않은 원인 질문인데 '저번에·지난번' 같은 말이 있으면 지난 사건 질문이다.

    - cause로 읽으면 '어느 배치를 볼까요?'로 되묻게 되므로(지금 볼 배치가 없을 때) 바로잡는다.
    - similar로 읽으면 보던 배치가 기준이 되어 답에 나온다. 질문에 '비슷한'이나 견줄 원인이 없고
      수율만 물었으면('전에도 수율 떨어진 적 있어? 그때 원인은?') 지난 사건 질문이다.
    - 질문에 없는 배치 번호(LLM이 대화에서 옮겨 온 보던 배치)는 버린다.
    """
    if plan.intent not in ("cause", "similar", "history") or not _PAST_WORDS.search(question):
        return plan
    batches = [b for b in plan.batch_nos if normalize_batch_no(b) in question]
    if plan.intent == "history":
        return plan.model_copy(update={"batch_nos": batches})
    if batches:
        return plan
    if plan.intent == "similar" and (
        _SIMILAR_WORDS.search(question)
        or _SAME_CAUSE_WORDS.search(question)
        or {*plan.metrics, *plan.factors} - _YIELD_NAMES
    ):
        return plan
    return plan.model_copy(update={"intent": "history", "batch_nos": [], "factors": []})


def apply_similar_hint(plan: ChatPlan, question: str) -> ChatPlan:
    """'비슷한·유사한'과 '배치·사례·사건'이 함께 있으면 원인이 비슷한 사건을 묻는 질문이다.

    analysis·cause로 읽으면 같은 제품 배치의 값만 보고 '비슷한 배치가 없다'고 답하고, history로
    읽으면 기준 배치(851) 자신의 사건을 돌려준다 (이슈 #75). 어순은 묻지 않는다
    ('717 배치 유사한 분말 수분 상승 보였었나?'). 두 배치를 직접 견주는 compare는 그대로 둔다.
    """
    if plan.intent not in SIMILAR_HINT_INTENTS:
        return plan
    if plan.intent == "compare" and len(plan.batch_nos) > 1:
        return plan
    if _SIMILAR_WORDS.search(question) and _CASE_WORDS.search(question):
        return plan.model_copy(update={"intent": "similar"})
    return plan


def _resolve_similar(
    plan: ChatPlan, session: ChatSessionMemory, data: BatchContextSet, explicit: list[str]
) -> Resolution:
    """비슷한 사건 질문: 기준 배치(`case_exclude`) + 지목한 원인 지표. 배치 툴도 함께 쓴다."""
    seen = list(session.focus.batch_nos) if session.focus and plan.batch_ref != "none" else []
    base = next(iter([*explicit, *seen]), None)
    names = [*plan.metrics, *plan.factors]
    if base is None and not names:
        return _resolve_history(session, explicit)
    batches = list(dict.fromkeys([*explicit, *seen]))[:MAX_CONTEXT_BATCHES]
    valid, issues = _classify_batches(data, batches)
    active = _pick_active(data, valid, base) if valid else None
    # 배치 데이터가 없거나 표에 없는 지표도 사건 툴이 해석하도록 질문의 표현 그대로 넘긴다
    resolved, unresolved = _resolve_variables(active, names)
    scopes = {b: scope_label(c) for b in valid if (c := data.context_of(b)) is not None}
    return Resolution(
        targets=ChatTargets(
            intent="similar",
            batch_nos=batches,
            process_name=active.scope.process_name if active is not None else None,
            factors=[*resolved, *unresolved],
            carried_over=not explicit and bool(seen),
            batch_scopes=scopes,
            cross_scope=len(set(scopes.values())) > 1,
        ),
        active=active,
        issues=[i for i in issues if i.kind == "batch_not_found"],
        case_exclude=[base] if base else [],
    )


def _resolve_history(session: ChatSessionMemory, explicit: list[str]) -> Resolution:
    """지난 사건 질문: 배치 데이터 없이 사건 툴. 배치를 쓰지 않았으면 종결된 최근 사건이라 되묻지
    않고(LLM의 clarification 무시), 보던 배치의 사건은 뺀다."""
    targets = ChatTargets(intent="history", batch_nos=explicit[:MAX_CONTEXT_BATCHES])
    focus = session.focus
    exclude = [] if explicit or focus is None else list(focus.batch_nos)
    return Resolution(targets=targets, case_exclude=exclude, past_only=not explicit)


def _resolve_report(
    plan: ChatPlan, session: ChatSessionMemory, data: BatchContextSet, explicit: list[str]
) -> Resolution:
    """사건 진행 질문: 질문의 배치 → 없으면 보던 배치. 배치 데이터가 있으면 배치 툴도 붙인다."""
    focus = session.focus
    carried = not explicit and plan.batch_ref == "focus" and focus is not None
    batches = explicit or (list(focus.batch_nos) if carried and focus else [])
    batches = batches[:MAX_CONTEXT_BATCHES]
    valid = [b for b in batches if data.context_of(b) is not None]
    active = _pick_active(data, valid, None) if valid else None
    targets = ChatTargets(
        intent="report",
        batch_nos=batches,
        process_name=active.scope.process_name if active is not None else None,
        carried_over=carried and bool(batches),
        batch_scopes={b: scope_label(c) for b in valid if (c := data.context_of(b)) is not None},
    )
    if plan.clarification:
        return Resolution(
            targets=targets,
            active=active,
            route="direct",
            needs_clarification=True,
            direct_answer=plan.clarification,
        )
    return Resolution(targets=targets, active=active)


def resolve_targets(
    plan: ChatPlan, session: ChatSessionMemory, data: BatchContextSet
) -> Resolution:
    focus = session.focus
    intent = plan.intent
    explicit = list(dict.fromkeys(normalize_batch_no(b) for b in plan.batch_nos if b.strip()))
    if intent == "history":
        return _resolve_history(session, explicit)
    if intent == "similar":
        return _resolve_similar(plan, session, data, explicit)
    if intent == "report":
        return _resolve_report(plan, session, data, explicit)
    carried = False
    if explicit:
        requested = explicit
        base = normalize_batch_no(plan.base_batch_no) if plan.base_batch_no else None
    elif plan.batch_ref == "interest_all" and session.interest:
        requested, carried = _recent_interest(session), True
        base = focus.base_batch_no if focus else None
    elif (
        plan.batch_ref == "focus"
        and intent not in BATCHLESS_INTENTS
        and focus is not None
        and focus.batch_nos
    ):
        requested, base, carried = list(focus.batch_nos), focus.base_batch_no, True
    else:
        requested, base = [], None
    requested = requested[:MAX_CONTEXT_BATCHES]

    # 이전이 비교였고 대상을 바꾸지 않은 후속 질문은 같은 방향으로 비교를 이어간다
    if carried and focus is not None and focus.intent == "compare" and intent == "lookup":
        intent = "compare"

    valid, issues = _classify_batches(data, requested)
    if base not in valid:
        base = None
    if intent == "compare" and base is None and valid:
        base = valid[0]
    active = _pick_active(data, valid, base)

    # 지표는 질문에 없으면 지금 보던 지표 (데이터 질문일 때만)
    inherit = intent in DATA_INTENTS and focus is not None
    metric_names = plan.metrics or (list(focus.metrics) if inherit and focus else [])
    metrics, unknown_metrics = (
        _resolve_variables(active, metric_names) if active is not None else ([], [])
    )
    unknown_metrics = [m for m in unknown_metrics if not is_focus_field(m)]
    if unknown_metrics:
        issues.append(
            ChatIssue(
                kind="unknown_metric",
                message=f"분석 데이터에 없는 지표: {', '.join(unknown_metrics)}.",
                variables=unknown_metrics,
            )
        )
    factors, unknown_factors = _resolve_variables(active, plan.factors)
    if unknown_factors:
        issues.append(
            ChatIssue(
                kind="insufficient_evidence",
                message=f"{', '.join(unknown_factors)} 기록이 분석 데이터에 없어 그 영향은 "
                "확인할 수 없습니다.",
                batches=valid,
                variables=unknown_factors,
            )
        )

    scopes = {b: scope_label(ctx) for b in valid if (ctx := data.context_of(b)) is not None}
    targets = ChatTargets(
        intent=intent,
        batch_nos=valid,
        base_batch_no=base,
        process_name=active.scope.process_name if active is not None else None,
        metrics=metrics,
        factors=factors,
        unknown_factors=unknown_factors,
        carried_over=carried,
        batch_scopes=scopes,
        cross_scope=len(set(scopes.values())) > 1,
    )

    def direct(answer: str, *, clarify: bool = False) -> Resolution:
        return Resolution(
            targets=targets,
            active=active,
            issues=issues,
            route="direct",
            needs_clarification=clarify,
            direct_answer=answer,
        )

    if plan.clarification:
        return direct(plan.clarification, clarify=True)
    batch_issues = [i for i in issues if i.batches and i.kind.startswith("batch_")]
    if requested and not valid:
        return direct(" ".join(i.message for i in batch_issues) + " 배치 번호를 확인해 주세요.")
    if intent == "compare" and len(valid) < 2:
        if batch_issues:
            return direct(" ".join(i.message for i in batch_issues) + " 비교할 수 없습니다.")
        if valid:
            return direct(f"{valid[0]}번 배치를 어느 배치와 비교할까요?", clarify=True)
        return direct(NEEDS_COMPARE_PROMPT, clarify=True)
    if intent == "cause" and not valid:
        return direct(NEEDS_BATCH_PROMPT, clarify=True)
    if intent == "cause" and unknown_factors and not factors:
        return direct(_undetermined_answer(valid, unknown_factors))
    if intent in DATA_INTENTS and active is None:
        return direct(NEEDS_SCOPE_PROMPT, clarify=True)
    return Resolution(targets=targets, active=active, issues=issues)


def update_session(
    session: ChatSessionMemory,
    *,
    targets: ChatTargets,
    needs_clarification: bool,
    data: BatchContextSet,
    sources: list[ChatSource],
    comparisons: list[ChatComparison],
) -> ChatSessionMemory:
    turn = session.turn + 1
    interest = {b.batch_no: b for b in session.interest}
    keep_targets = targets.intent in SESSION_KEEPING_INTENTS or (
        targets.intent == "similar" and session.focus is not None
    )
    for batch in [] if keep_targets else targets.batch_nos:
        ctx = data.context_of(batch)
        previous = interest.get(batch)
        interest[batch] = InterestBatch(
            batch_no=batch,
            product_code=ctx.scope.product_code if ctx else previous and previous.product_code,
            process_name=ctx.scope.process_name if ctx else previous and previous.process_name,
            last_turn=turn,
        )
    kept = sorted(interest.values(), key=lambda b: b.last_turn, reverse=True)
    keep = {b.batch_no for b in kept[:MAX_INTEREST_BATCHES]}
    ordered = [b for b in interest.values() if b.batch_no in keep]

    focus = session.focus
    if targets.batch_nos and not needs_clarification and not keep_targets:
        metrics = targets.metrics or list(dict.fromkeys(c.variable for c in comparisons))
        focus = ChatFocus(
            batch_nos=targets.batch_nos,
            base_batch_no=targets.base_batch_no,
            process_name=targets.process_name,
            metrics=metrics,
            intent=targets.intent,
        )

    recent = {s.chunk_id: s for s in [*sources, *session.recent_sources]}
    return ChatSessionMemory(
        turn=turn,
        focus=focus,
        interest=ordered,
        recent_sources=list(recent.values())[:MAX_RECENT_SOURCES],
    )
