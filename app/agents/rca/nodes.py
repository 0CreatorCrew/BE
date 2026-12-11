"""RCA 그래프 노드. LLM 출력은 그대로 믿지 않고 여기서 검증·보정한다.

| 단계 | 노드 | 방식 |
|---|---|---|
| 1 데이터 분석·모델 학습 | gather | 결정적 (`screening.compare_deviations` → `fit_model`) |
| 2 가설 세우기 | hypothesize | LLM + `normalize_hypotheses` |
| 3 5 Why | five_why | 서브그래프 (가설별 Send) |
| 4 수율과의 관계 확인 | relate | 결정적 (Spearman·Mann-Whitney, Holm) |
| 5 겹치는지 확인 | consolidate | LLM + `normalize_groups` |
| 6 원인 번호 매기기 | prioritize | 결정적 점수 + LLM 판정 + `scoring.guard_status` |
| 6 보고서 | draft | LLM 보고서 서술 + 결정적 조립 (`assemble_result`) |

진행 이벤트: 노드는 일을 시작할 때 `event="start"`
(문구 = `PHASE_LABELS[phase]`, 화면의 '지금 하는 일'), 끝날 때 `event="done"`
(문구 = `progress_text`, 화면의 '한 일')을 낸다. 둘 다 `phase`를 싣는다.
"""

import logging
from collections.abc import Sequence
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from app.agents.model_routing import ModelFactory, task_config, task_model
from app.agents.progress import emit_step
from app.agents.rca import progress_text as pt
from app.agents.rca import prompts, scoring
from app.agents.rca.five_why import (
    data_gap_chain,
    failed_chain,
    max_tool_calls,
)
from app.agents.rca.screening import (
    assemble_screening,
    compare_deviations,
    fit_model,
    format_value,
)
from app.agents.rca.state import CONTEXT_KEY, FiveWhyTask, RcaState
from app.agents.tools import analysis
from app.agents.tools._tooling import as_context
from app.core.exceptions import StatsInputError
from app.core.llm_models import ModelTask
from app.schemas.investigation import AgentStep, Category6M, InvestigationContext
from app.schemas.rca import PHASE_LABELS
from app.schemas.rca_agent import (
    CATEGORY_ORDER,
    MAX_HYPOTHESES,
    MAX_PER_CATEGORY,
    AssessmentDraftList,
    CauseGroup,
    CauseGroupDraftList,
    EvidenceRow,
    FiveWhyChain,
    Hypothesis,
    HypothesisAssessment,
    HypothesisDraft,
    HypothesisDraftList,
    HypothesisOutcome,
    RcaResult,
    ReportDraft,
    ReviewStatus,
    RootCauseResult,
    Screening,
    StatSupport,
    VariableStat,
)
from app.schemas.stats import GroupSplit

logger = logging.getLogger(__name__)

MAX_KEY_VARIABLES = 3
MAX_FACTORS = 6
NO_DATA_GAP = "분석 데이터 없음"


def _ctx(state: dict[str, Any]) -> InvestigationContext:
    return as_context(state[CONTEXT_KEY], CONTEXT_KEY)


def _yield_text(ctx: InvestigationContext) -> str:
    return f"{ctx.focus.yield_pct}%" if ctx.focus.yield_pct is not None else "낮았"


# ── 1 데이터 분석·모델 학습 ─────────────────────────────────────────────────────────────


def _start(stage: int, phase: str, **data: Any) -> AgentStep:
    """일을 시작할 때. 화면의 '지금 하는 일'이 된다 (한 일 목록에는 나오지 않는다)."""
    return emit_step(stage, PHASE_LABELS[phase], event="start", phase=phase, **data)


def _done(stage: int, phase: str, text: str, **data: Any) -> AgentStep:
    """일이 끝났을 때. 화면의 한 일 목록에 남는다."""
    return emit_step(stage, text, event="done", phase=phase, **data)


MAX_TOP_FACTORS = 2


async def gather(state: RcaState) -> dict:
    ctx = _ctx(state)
    _start(1, "compare")
    deviations, warnings = await compare_deviations(ctx)
    n_outliers = sum(d.outlier for d in deviations)
    compared = _done(
        1,
        "compare",
        pt.compare_done(ctx.scope.n_reference_batches, len(deviations), n_outliers),
        n_batches=len(ctx.table.row_ids),
        n_reference_batches=ctx.scope.n_reference_batches,
        n_items=len(deviations),
        n_outliers=n_outliers,
    )

    _start(1, "train")
    model = await fit_model(ctx)
    ranks = model.importance_ranks
    top = [ctx.variables[v].label for v in sorted(ranks, key=ranks.__getitem__)[:MAX_TOP_FACTORS]]
    fit = model.fit
    trained = _done(
        1,
        "train",
        pt.train_done(fit, top),
        **(
            {"skipped": True}
            if fit is None
            else {
                "n_rows": fit.n_rows,
                "n_variables": fit.n_variables,
                "oob_score": fit.oob_score,
                "for_reference": fit.for_reference,
            }
        ),
    )
    screening = assemble_screening(ctx, deviations, model, warnings)
    return {"screening": screening, "steps": [compared, trained]}


# ── 2 가설 세우기 ─────────────────────────────────────────────────────────────


def _resolve_variable(ctx: InvestigationContext, name: str) -> str | None:
    try:
        resolved = analysis.resolve_variable_name(ctx, name)
    except StatsInputError:
        return None
    return resolved if ctx.variables[resolved].role == "factor" else None


def normalize_hypotheses(
    drafts: Sequence[HypothesisDraft], ctx: InvestigationContext, screening: Screening
) -> list[Hypothesis]:
    """6M 칸 6개를 보장하고(빠진 범주는 자리 가설), 범주당 2개·전체 8개로 자르고 H1..에 번호."""
    with_data = set(screening.categories_with_data)
    top_by_category: dict[str, Any] = {}
    for d in screening.deviations:
        if d.category_6m is not None:
            top_by_category.setdefault(d.category_6m, d)

    grouped: dict[Category6M, list[Hypothesis]] = {c: [] for c in CATEGORY_ORDER}
    for draft in drafts:
        bucket = grouped[draft.category_6m]
        if len(bucket) >= MAX_PER_CATEGORY:
            continue
        variables = [
            v for v in (_resolve_variable(ctx, n) for n in draft.key_variables) if v is not None
        ]
        variables = list(dict.fromkeys(variables))[:MAX_KEY_VARIABLES]
        if not variables and draft.category_6m in with_data:
            top = top_by_category.get(draft.category_6m)
            variables = [top.variable] if top is not None else []
        bucket.append(
            Hypothesis(
                code="",
                category_6m=draft.category_6m,
                title=draft.title.strip()[:100],
                statement=draft.statement.strip(),
                key_variables=variables,
                key_value=(draft.key_value or "").strip()[:50] or None,
                data_gap=None if variables else NO_DATA_GAP,
            )
        )

    for category, bucket in grouped.items():
        if bucket:
            continue
        top = top_by_category.get(category)
        if top is not None:
            bucket.append(
                Hypothesis(
                    code="",
                    category_6m=category,
                    title=top.label[:100],
                    statement=f"{top.label}이(가) 평소와 달라 수율에 영향을 주었는지 확인한다",
                    key_variables=[top.variable],
                    key_value=format_value(top.current, top.unit),
                )
            )
        else:
            bucket.append(
                Hypothesis(
                    code="",
                    category_6m=category,
                    title=f"{category} 기록 없음",
                    statement=f"{category} 관련 기록이 분석 데이터에 없어 "
                    "영향 여부를 확인할 수 없다",
                    data_gap=NO_DATA_GAP,
                )
            )

    # 범주마다 첫 가설은 남기고, 두 번째 가설로 전체 8개까지 채운다.
    firsts = [grouped[c][0] for c in CATEGORY_ORDER]
    seconds = [h for c in CATEGORY_ORDER for h in grouped[c][1:]]
    kept = {id(h) for h in [*firsts, *seconds][:MAX_HYPOTHESES]}
    ordered = [h for c in CATEGORY_ORDER for h in grouped[c] if id(h) in kept]
    return [h.model_copy(update={"code": f"H{i}"}) for i, h in enumerate(ordered, start=1)]


def _cell(h: Hypothesis, status: str) -> dict[str, Any]:
    return {
        "category_6m": h.category_6m,
        "hypothesis_code": h.code,
        "title": h.title,
        "detail": h.key_value,
        "status": status,
    }


def make_hypothesize(factory: ModelFactory):
    async def hypothesize(state: RcaState, config: RunnableConfig) -> dict:
        ctx = _ctx(state)
        screening = state["screening"]
        _start(2, "hypothesize")
        model_task = ModelTask.RCA_HYPOTHESIZE
        structured = task_model(factory, config, model_task).with_structured_output(
            HypothesisDraftList
        )
        drafts = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                HumanMessage(prompts.hypothesize_prompt(ctx, screening)),
            ],
            task_config(config, model_task),
        )
        hypotheses = normalize_hypotheses(drafts.hypotheses, ctx, screening)
        step = _done(
            2,
            "hypothesize",
            pt.hypothesize_done(len(hypotheses)),
            five_why_total=len(hypotheses),
            cells=[_cell(h, "대기") for h in hypotheses],
        )
        return {"hypotheses": hypotheses, "steps": [step]}

    return hypothesize


# ── 3 5 Why ──────────────────────────────────────────────────────────────────


def make_five_why(five_why_graph):
    async def five_why(task: FiveWhyTask, config: RunnableConfig) -> dict:
        hypothesis = task["hypothesis"]
        ctx = as_context(task[CONTEXT_KEY], CONTEXT_KEY)
        _start(3, "five_why", **_cell(hypothesis, "5 Why 중"))
        failed = False
        if hypothesis.data_gap is not None:
            chain = data_gap_chain(hypothesis, _yield_text(ctx))
        else:
            sub_config = {**config, "recursion_limit": 2 * max_tool_calls(config) + 10}
            try:
                out = await five_why_graph.ainvoke(
                    {
                        CONTEXT_KEY: ctx,
                        "screening": task["screening"],
                        "hypothesis": hypothesis,
                    },
                    sub_config,
                )
                chain = out["chain"]
            except Exception as exc:
                # 가설 하나가 실패해도 나머지 분석은 이어 간다. 보류·한계사항으로 남는다.
                logger.warning(
                    "five why failed",
                    extra={"hypothesis_code": hypothesis.code, "error_type": type(exc).__name__},
                )
                chain = failed_chain(hypothesis)
                failed = True
        outcome = pt.five_why_outcome(
            data_gap=hypothesis.data_gap is not None, failed=failed, n_confirmed=chain.n_confirmed
        )
        text = pt.five_why_done(
            hypothesis.category_6m, hypothesis.title, outcome, len(chain.whys), chain.n_confirmed
        )
        step = _done(
            3,
            "five_why",
            text,
            outcome=outcome,
            n_whys=len(chain.whys),
            n_confirmed=chain.n_confirmed,
            stop_reason=chain.stop_reason,
            **_cell(hypothesis, "5 Why 끝"),
        )
        return {"five_whys": [chain], "steps": [step]}

    return five_why


# ── 4 통계 검정 (수율과의 관계) ──────────────────────────────────────────────────────


async def _safe(coro) -> dict[str, Any] | None:
    try:
        return await coro
    except StatsInputError:
        return None


async def relate(state: RcaState) -> dict:
    ctx = _ctx(state)
    screening = state["screening"]
    _start(4, "relate")
    variables = list(
        dict.fromkeys(v for h in state["hypotheses"] if h.data_gap is None for v in h.key_variables)
    )
    corr: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, Any]] = {}
    if variables:
        # Holm 보정 family = 모든 가설의 핵심 변수 (한 번에 검정).
        spearman = await _safe(
            analysis.correlate_with_outcome(ctx, variables=variables, top_k=len(variables))
        )
        corr = {r["variable"]: r for r in (spearman or {}).get("results", [])}
        mann_whitney = await _safe(
            analysis.compare_groups(
                ctx,
                variables=variables,
                groups=GroupSplit(
                    column=ctx.outcome,
                    threshold=float(ctx.focus.yield_lower_limit),
                    case_when="below",
                ),
                top_k=len(variables),
            )
        )
        groups = {r["variable"]: r for r in (mann_whitney or {}).get("results", [])}

    deviations = {d.variable: d for d in screening.deviations}
    support: dict[str, StatSupport] = {}
    for h in state["hypotheses"]:
        rows = []
        for v in h.key_variables:
            d, c, g = deviations.get(v), corr.get(v), groups.get(v)
            rows.append(
                VariableStat(
                    variable=v,
                    z=d.z if d else None,
                    outlier=d.outlier if d else False,
                    rho=c["rho"] if c else None,
                    spearman_p_adjusted=c["p_adjusted"] if c else None,
                    spearman_significant=bool(c and c["significant"]),
                    group_p_adjusted=g["p_adjusted"] if g else None,
                    group_significant=bool(g and g["significant"]),
                    shap_rank=screening.importance_ranks.get(v),
                )
            )
        support[h.code] = StatSupport(hypothesis_code=h.code, variables=rows)

    tested = set(corr) | set(groups)
    n_significant = sum(
        bool(corr.get(v, {}).get("significant") or groups.get(v, {}).get("significant"))
        for v in tested
    )
    step = _done(
        4,
        "relate",
        pt.relate_done(len(tested), n_significant),
        n_tested=len(tested),
        n_significant=n_significant,
    )
    return {"stat_support": support, "steps": [step]}


# ── 5 같은 원인 묶기 ───────────────────────────────────────────────────────────


def _chains(state: RcaState) -> dict[str, FiveWhyChain]:
    return {c.hypothesis_code: c for c in state.get("five_whys", [])}


def _hypothesis_brief(h: Hypothesis, chain: FiveWhyChain | None) -> dict[str, Any]:
    return {
        "code": h.code,
        "category_6m": h.category_6m,
        "title": h.title,
        "statement": h.statement,
        "key_value": h.key_value,
        "data_gap": h.data_gap,
        "verdict": chain.verdict if chain else None,
        "whys": [
            {"q": w.question, "a": w.answer, "confirmation": w.confirmation}
            for w in (chain.whys if chain else [])
        ],
        "stop_reason": chain.stop_reason if chain else None,
    }


def normalize_groups(
    drafts: CauseGroupDraftList, hypotheses: Sequence[Hypothesis]
) -> list[CauseGroup]:
    """모든 가설이 정확히 한 그룹에.

    모르는 코드는 버리고, 빠진 가설·data_gap 가설은 혼자 한 그룹.
    """
    by_code = {h.code: h for h in hypotheses}
    used: set[str] = set()
    groups: list[CauseGroup] = []
    for draft in drafts.groups:
        codes = [
            c
            for c in dict.fromkeys(draft.hypothesis_codes)
            if c in by_code and c not in used and by_code[c].data_gap is None
        ]
        if not codes:
            continue
        used.update(codes)
        groups.append(
            CauseGroup(
                hypothesis_codes=codes,
                title=draft.title.strip()[:100],
                cause_desc=draft.cause_desc.strip(),
            )
        )
    for h in hypotheses:
        if h.code not in used:
            groups.append(
                CauseGroup(hypothesis_codes=[h.code], title=h.title, cause_desc=h.statement)
            )
    return groups


def make_consolidate(factory: ModelFactory):
    async def consolidate(state: RcaState, config: RunnableConfig) -> dict:
        hypotheses = state["hypotheses"]
        chains = _chains(state)
        _start(5, "consolidate")
        model_task = ModelTask.RCA_CONSOLIDATE
        structured = task_model(factory, config, model_task).with_structured_output(
            CauseGroupDraftList
        )
        drafts = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                HumanMessage(
                    prompts.consolidate_prompt(
                        [_hypothesis_brief(h, chains.get(h.code)) for h in hypotheses]
                    )
                ),
            ],
            task_config(config, model_task),
        )
        groups = normalize_groups(drafts, hypotheses)
        by_code = {h.code: h for h in hypotheses}
        n_candidates = sum(
            1 for g in groups if any(by_code[c].data_gap is None for c in g.hypothesis_codes)
        )
        n_with_data = sum(h.data_gap is None for h in hypotheses)
        step = _done(
            5,
            "consolidate",
            pt.consolidate_done(n_with_data, n_candidates),
            n_groups=len(groups),
            n_candidates=n_candidates,
        )
        return {"cause_groups": groups, "steps": [step]}

    return consolidate


# ── 6 원인 순위·보고서 ────────────────────────────────────────────────────────


def rank_hypotheses(
    hypotheses: Sequence[Hypothesis],
    chains: dict[str, FiveWhyChain],
    support: dict[str, StatSupport],
    groups: Sequence[CauseGroup],
    proposed: dict[str, tuple[ReviewStatus, str]],
) -> list[HypothesisAssessment]:
    """점수 계산 → LLM 판정에 가드 적용 → 우선순위 → 채택 그룹에 R1.. 번호."""
    scored = {
        h.code: scoring.score_hypothesis(h, chains.get(h.code), support.get(h.code))
        for h in hypotheses
    }
    statuses: dict[str, ReviewStatus] = {}
    rationales: dict[str, str] = {}
    for h in hypotheses:
        score = scored[h.code]
        default: ReviewStatus = "미확인" if h.data_gap else "보류"
        status, rationale = proposed.get(h.code, (default, ""))
        guarded = scoring.guard_status(status, h, chains.get(h.code), score)
        statuses[h.code] = guarded
        note = "" if guarded == status else f" (근거 규칙에 따라 {status} → {guarded})"
        rationales[h.code] = (rationale or _default_rationale(h, chains.get(h.code))) + note

    if "채택" not in statuses.values():
        # 채택 원인이 없으면 CAPA를 쓸 수 없다. 근거 규칙을 통과하는 최고 점수 가설을 채택한다.
        eligible = [
            h
            for h in hypotheses
            if statuses[h.code] == "보류"
            and scoring.guard_status("채택", h, chains.get(h.code), scored[h.code]) == "채택"
        ]
        if eligible:
            best = max(eligible, key=lambda h: scored[h.code].total)
            statuses[best.code] = "채택"
            rationales[best.code] += " (근거 규칙을 통과한 최고 점수 가설이라 채택)"

    order = scoring.priority_order(
        (h.code, statuses[h.code], scored[h.code].total) for h in hypotheses
    )
    priority = {code: i for i, code in enumerate(order, start=1)}

    group_of = {code: g for g in groups for code in g.hypothesis_codes}
    labels: dict[str, str] = {}
    cause_no = 0
    for code in order:
        if statuses[code] != "채택" or code in labels:
            continue
        cause_no += 1
        for member in group_of[code].hypothesis_codes:
            if statuses[member] in ("채택", "보류"):
                labels[member] = f"R{cause_no}"

    return [
        HypothesisAssessment(
            hypothesis_code=code,
            review_status=statuses[code],
            priority=priority[code],
            score=scored[code],
            rationale=rationales[code],
            cause_label=labels.get(code),
        )
        for code in order
    ]


def _default_rationale(h: Hypothesis, chain: FiveWhyChain | None) -> str:
    if h.data_gap:
        return f"{h.category_6m} 관련 분석 데이터가 없어 판단할 수 없음"
    n = chain.n_confirmed if chain else 0
    return f"확인된 Why {n}개"


def make_prioritize(factory: ModelFactory):
    async def prioritize(state: RcaState, config: RunnableConfig) -> dict:
        hypotheses = state["hypotheses"]
        chains = _chains(state)
        support = state.get("stat_support", {})
        groups = state["cause_groups"]
        _start(6, "prioritize")
        items = []
        for h in hypotheses:
            score = scoring.score_hypothesis(h, chains.get(h.code), support.get(h.code))
            items.append(
                {
                    **_hypothesis_brief(h, chains.get(h.code)),
                    "n_confirmed_whys": chains[h.code].n_confirmed if h.code in chains else 0,
                    "score": score.model_dump(),
                    "group": next(
                        g.hypothesis_codes for g in groups if h.code in g.hypothesis_codes
                    ),
                }
            )
        model_task = ModelTask.RCA_PRIORITIZE
        structured = task_model(factory, config, model_task).with_structured_output(
            AssessmentDraftList
        )
        drafts = await structured.ainvoke(
            [
                SystemMessage(prompts.SYSTEM_BASE),
                HumanMessage(prompts.prioritize_prompt(items, scoring.ADOPT_THRESHOLD)),
            ],
            task_config(config, model_task),
        )
        proposed = {a.hypothesis_code: (a.review_status, a.rationale) for a in drafts.assessments}
        assessments = rank_hypotheses(hypotheses, chains, support, groups, proposed)
        group_of = {code: g for g in groups for code in g.hypothesis_codes}
        causes: dict[str, str] = {}
        for a in assessments:  # 우선순위 순서 → 원인마다 가장 앞선 가설의 그룹 제목
            if a.cause_label and a.cause_label not in causes:
                causes[a.cause_label] = group_of[a.hypothesis_code].title
        ordered = sorted(causes.items(), key=lambda kv: _label_key(kv[0]))
        step = _done(
            6,
            "prioritize",
            pt.prioritize_done(ordered),
            cause_labels=[label for label, _ in ordered],
            cells=[
                {
                    "category_6m": h.category_6m,
                    "hypothesis_code": a.hypothesis_code,
                    "status": "결과",
                    "cause_label": a.cause_label,
                    "review_status": a.review_status,
                }
                for a in assessments
                for h in hypotheses
                if h.code == a.hypothesis_code
            ],
        )
        return {"assessments": assessments, "steps": [step]}

    return prioritize


def _label_key(label: str) -> int:
    return int(label[1:]) if label[1:].isdigit() else 0


# ── 결과 조립 ────────────────────────────────────────────────────────────────


def _related_label(statuses: Sequence[HypothesisOutcome]) -> str:
    labels = sorted({h.cause_label for h in statuses if h.cause_label}, key=_label_key)
    if labels:
        return ",".join(labels)
    if any(h.review_status == "보류" for h in statuses):
        return "보류"
    return "?"


def build_evidence_rows(
    ctx: InvestigationContext, screening: Screening, outcomes: Sequence[HypothesisOutcome]
) -> list[EvidenceRow]:
    """근거 자료 표. 가설의 핵심 변수 + 조사 배치 기록 + 데이터 없는 6M.

    상위 6개 변수(채택 원인 먼저, |z| 큰 순)가 영향을 준 인자(factor_order 1~6).
    """
    deviations = {d.variable: d for d in screening.deviations}
    users: dict[str, list[HypothesisOutcome]] = {}
    for h in outcomes:
        for v in h.key_variables:
            users.setdefault(v, []).append(h)

    rows: list[EvidenceRow] = []
    seen: set[tuple[str, str]] = set()

    def add(row: EvidenceRow) -> None:
        key = (row.source_system, row.data_item)
        if key not in seen:
            seen.add(key)
            rows.append(row)

    variable_rows: list[tuple[EvidenceRow, tuple]] = []
    for variable, hs in users.items():
        info = ctx.variables[variable]
        d = deviations.get(variable)
        row = EvidenceRow(
            category_6m=info.category_6m or hs[0].category_6m,
            source_system=info.source_system,
            data_item=info.label[:50],
            data_detail=f"비교 {ctx.scope.n_reference_batches}배치 중앙값 대비",
            current_value=format_value(d.current if d else None, info.unit) or "기록 없음",
            usual_value=format_value(d.usual if d else None, info.unit),
            related_causes=_related_label(hs),
            variable_name=variable,
        )
        adopted = any(h.cause_label for h in hs)
        rank_key = (0 if adopted else 1, -(abs(d.z) if d and d.z is not None else 0))
        variable_rows.append((row, rank_key))

    variable_rows.sort(key=lambda x: x[1])
    n_factors = 0
    for row, _ in variable_rows:
        order = None
        if n_factors < MAX_FACTORS and row.current_value != "기록 없음":
            n_factors += 1
            order = n_factors
        add(row.model_copy(update={"factor_order": order}))

    record = screening.focus_record
    by_category = {h.category_6m: h for h in outcomes}
    if record is not None:
        facts = [
            ("자재", "MES", "주성분 로트", ", ".join(ctx.focus.material_lots) or None),
            ("설비", "설비 이력", "정지 사유", record.stop_reason),
            ("방법", "MES", "수율 이탈 사유", record.yield_out_reason),
        ]
        for category, source, item, value in facts:
            related = by_category.get(category)
            add(
                EvidenceRow(
                    category_6m=category,
                    source_system=source,
                    data_item=item,
                    data_detail=f"Batch {ctx.focus.batch_no} 기록",
                    current_value=(value or "기록 없음")[:50],
                    related_causes=_related_label([related]) if related else None,
                )
            )

    for h in outcomes:
        if h.key_variables or h.review_status != "미확인":
            continue
        add(
            EvidenceRow(
                category_6m=h.category_6m,
                source_system="기타",
                data_item=h.title[:50],
                data_detail="분석 데이터에 없음 — 추가 조사 필요",
                current_value="기록 없음",
                related_causes="?",
            )
        )
    return rows


def assemble_result(
    ctx: InvestigationContext,
    screening: Screening,
    hypotheses: Sequence[Hypothesis],
    chains: dict[str, FiveWhyChain],
    groups: Sequence[CauseGroup],
    assessments: Sequence[HypothesisAssessment],
    report: ReportDraft,
) -> RcaResult:
    by_code = {h.code: h for h in hypotheses}
    outcomes: list[HypothesisOutcome] = []
    for a in assessments:
        h = by_code[a.hypothesis_code]
        chain = chains.get(h.code)
        outcomes.append(
            HypothesisOutcome(
                code=h.code,
                category_6m=h.category_6m,
                title=h.title,
                statement=h.statement,
                key_variables=h.key_variables,
                key_value=h.key_value,
                review_status=a.review_status,
                priority=a.priority,
                score=a.score.total,
                rationale=a.rationale,
                cause_label=a.cause_label,
                whys=chain.whys if chain else [],
                stop_reason=chain.stop_reason if chain else None,
            )
        )

    root_causes: list[RootCauseResult] = []
    for label in sorted({o.cause_label for o in outcomes if o.cause_label}, key=_label_key):
        members = sorted((o for o in outcomes if o.cause_label == label), key=lambda o: o.priority)
        primary = members[0]
        group = next(g for g in groups if primary.code in g.hypothesis_codes)
        evidence = [f"{o.code} {o.category_6m}: {o.rationale}" for o in members] + [
            f"Why {w.seq} {w.answer} — " + "; ".join(e.summary for e in w.evidence)
            for o in members
            for w in o.whys
            if w.confirmation == "확인"
        ]
        root_causes.append(
            RootCauseResult(
                cause_no=_label_key(label),
                category_6m=primary.category_6m,
                title=group.title,
                cause_desc=group.cause_desc,
                adoption_evidence="\n".join(evidence),
                hypothesis_codes=[o.code for o in members],
                primary_code=primary.code,
            )
        )

    rows = build_evidence_rows(ctx, screening, outcomes)
    sources = sorted({r.source_system for r in rows})
    documents = sorted(
        {
            f"{e.ref.label} {e.ref.location or ''}".strip()
            for o in outcomes
            for w in o.whys
            for e in w.evidence
            if e.kind == "document" and e.ref is not None
        }
    )
    evidence_ref = "; ".join(
        [
            f"배치 비교 {ctx.scope.product_code} · {ctx.scope.process_name} "
            f"{ctx.scope.n_reference_batches}배치 ({', '.join(sources)})",
            *documents,
        ]
    )
    n_by_status = {s: sum(o.review_status == s for o in outcomes) for s in scoring.STATUS_ORDER}
    causes = ", ".join(f"{r.label} {r.category_6m} {r.title}" for r in root_causes) or "없음"
    summary = (
        f"Batch {ctx.focus.batch_no} RCA: 채택 원인 {causes} / 보류 {n_by_status['보류']}개, "
        f"미확인 {n_by_status['미확인']}개, 기각 {n_by_status['기각']}개"
    )
    return RcaResult(
        hypotheses=outcomes,
        root_causes=root_causes,
        evidence_rows=rows,
        report=report,
        department=ctx.focus.department,
        evidence_ref=evidence_ref,
        similar_cases=screening.similar_cases,
        summary=summary,
    )


def make_draft(factory: ModelFactory):
    async def draft(state: RcaState, config: RunnableConfig) -> dict:
        ctx = _ctx(state)
        screening = state["screening"]
        hypotheses = state["hypotheses"]
        chains = _chains(state)
        assessments = state["assessments"]
        by_code = {h.code: h for h in hypotheses}
        _start(6, "draft")
        payload = {
            "focus": prompts.focus_digest(ctx, screening),
            "scope": {
                "product": ctx.scope.product_code,
                "process": ctx.scope.process_name,
                "n_reference_batches": ctx.scope.n_reference_batches,
                "batches": f"{ctx.table.row_ids[0]}~{ctx.table.row_ids[-1]}",
                "sources": sorted({v.source_system for v in ctx.variables.values()}),
            },
            "hypotheses": [
                {
                    **_hypothesis_brief(by_code[a.hypothesis_code], chains.get(a.hypothesis_code)),
                    "review_status": a.review_status,
                    "cause_label": a.cause_label,
                    "priority": a.priority,
                    "rationale": a.rationale,
                }
                for a in assessments
            ],
            "groups": [g.model_dump() for g in state["cause_groups"]],
        }
        model_task = ModelTask.RCA_DRAFT
        structured = task_model(factory, config, model_task).with_structured_output(ReportDraft)
        report = await structured.ainvoke(
            [SystemMessage(prompts.SYSTEM_BASE), HumanMessage(prompts.report_prompt(payload))],
            task_config(config, model_task),
        )
        result = assemble_result(
            ctx, screening, hypotheses, chains, state["cause_groups"], assessments, report
        )
        step = _done(6, "draft", pt.DRAFT_DONE)
        return {
            "result": result,
            "messages": [AIMessage(content=result.summary)],
            "steps": [step],
        }

    return draft
