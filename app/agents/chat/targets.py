"""질문 이해(`ChatPlan`) + 이전 대화 맥락 → 확정 대상·경로. 결정적 순수 함수.

규칙
- 질문에 배치를 명시하면 그것을 쓴다. 없으면 이전 맥락의 배치와 비교 기준(방향)을 이어받는다.
  이전 질문이 비교였고 이번 질문이 대상 없이 지표만 바꾸면("그럼 평균 타정 압력은?")
  비교를 이어간다.
- 지표도 질문에 있으면 그것, 없으면 이전 맥락.
- 배치는 컨텍스트에서 상태를 구별한다: 표에 있음 / DB에 없음(`batch_not_found`) / 범위 밖.
- 경로
  - `direct`: LLM 없이 정해진 문장으로 답한다 — 확인 질문, 대상 배치가 모두 없음,
    원인 질문인데 지목한 요인이 분석 데이터에 하나도 없음(원인을 확정할 수 없음).
  - `agent`: 툴 루프로 답한다.
"""

from pydantic import BaseModel

from app.agents.chat.state import ChatRoute
from app.agents.tools import analysis
from app.agents.tools.lookup import normalize_batch_no
from app.core.exceptions import StatsInputError
from app.schemas.chat import ChatContext, ChatIssue
from app.schemas.chat_agent import ChatPlan, ChatTargets
from app.schemas.investigation import InvestigationContext

NEEDS_BATCH_PROMPT = "어느 배치를 볼까요? 배치 번호를 알려 주세요. (예: 851번)"
NEEDS_COMPARE_PROMPT = "비교할 배치 번호를 알려 주세요. (예: 850번과 851번)"


class Resolution(BaseModel):
    targets: ChatTargets
    issues: list[ChatIssue] = []
    route: ChatRoute = "agent"
    needs_clarification: bool = False
    direct_answer: str | None = None


def _batches_text(batches: list[str]) -> str:
    return ", ".join(f"{b}번" for b in batches)


def _resolve_variables(ctx: InvestigationContext, names: list[str]) -> tuple[list[str], list[str]]:
    """(표의 변수 이름, 해석 못 한 원래 표현)."""
    resolved: list[str] = []
    unknown: list[str] = []
    for name in dict.fromkeys(n.strip() for n in names if n.strip()):
        try:
            resolved.append(analysis.resolve_variable_name(ctx, name))
        except StatsInputError:
            unknown.append(name)
    return list(dict.fromkeys(resolved)), unknown


def _classify_batches(
    ctx: InvestigationContext, requested: list[str]
) -> tuple[list[str], list[ChatIssue]]:
    """(표에 있는 배치, 상태 issue). 없는 배치와 범위 밖 배치를 구별한다."""
    known = set(ctx.table.row_ids)
    valid = [b for b in requested if b in known]
    issues: list[ChatIssue] = []
    not_found = [b for b in requested if b not in known and b in ctx.missing_batch_nos]
    if not_found:
        issues.append(
            ChatIssue(
                kind="batch_not_found",
                message=f"{_batches_text(not_found)} 배치는 제조 기록에 없습니다.",
                batches=not_found,
            )
        )
    for batch in requested:
        if batch in known or batch in not_found:
            continue
        reason = ctx.excluded_batches.get(
            batch, f"{ctx.scope.product_code} · {ctx.scope.process_name} 분석 표에 없음"
        )
        issues.append(
            ChatIssue(
                kind="batch_out_of_scope",
                message=f"{batch}번 배치는 분석 범위 밖입니다 ({reason}).",
                batches=[batch],
            )
        )
    return valid, issues


def _undetermined_answer(batches: list[str], factors: list[str]) -> str:
    factor = "·".join(factors)
    subject = f"{_batches_text(batches)} 배치" if batches else "이 배치"
    return (
        f"{subject}의 분석 데이터에는 {factor} 기록이 없어, 수율이 {factor} 때문에 낮았는지 "
        "확정할 수 없습니다. 셋업 시간·정지 시간·원료 시험값처럼 기록이 있는 항목으로 "
        "원인을 살펴볼 수 있습니다."
    )


def resolve_targets(
    plan: ChatPlan, prior: ChatContext | None, ctx: InvestigationContext
) -> Resolution:
    explicit = list(dict.fromkeys(normalize_batch_no(b) for b in plan.batch_nos if b.strip()))
    carried = not explicit and prior is not None and bool(prior.batch_nos)
    if explicit:
        requested = explicit
        base = normalize_batch_no(plan.base_batch_no) if plan.base_batch_no else None
    elif carried and prior is not None:
        requested = list(prior.batch_nos)
        base = prior.base_batch_no
    else:
        requested, base = [], None

    intent = plan.intent
    # 이전이 비교였고 대상을 바꾸지 않은 후속 질문은 같은 방향으로 비교를 이어간다
    if carried and prior is not None and prior.intent == "compare" and intent == "lookup":
        intent = "compare"

    valid, issues = _classify_batches(ctx, requested)
    if base not in valid:
        base = None
    if intent == "compare" and base is None and valid:
        base = valid[0]

    metric_names = plan.metrics or (list(prior.metrics) if prior else [])
    metrics, unknown_metrics = _resolve_variables(ctx, metric_names)
    if unknown_metrics:
        issues.append(
            ChatIssue(
                kind="unknown_metric",
                message=f"분석 데이터에 없는 지표: {', '.join(unknown_metrics)}.",
                variables=unknown_metrics,
            )
        )
    factors, unknown_factors = _resolve_variables(ctx, plan.factors)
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

    targets = ChatTargets(
        intent=intent,
        batch_nos=valid,
        base_batch_no=base,
        process_name=ctx.scope.process_name,
        metrics=metrics,
        factors=factors,
        unknown_factors=unknown_factors,
        carried_over=carried,
    )

    def direct(answer: str, *, clarify: bool = False) -> Resolution:
        return Resolution(
            targets=targets,
            issues=issues,
            route="direct",
            needs_clarification=clarify,
            direct_answer=answer,
        )

    if plan.clarification:
        return direct(plan.clarification, clarify=True)
    batch_issues = [i for i in issues if i.kind in ("batch_not_found", "batch_out_of_scope")]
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
    return Resolution(targets=targets, issues=issues)
