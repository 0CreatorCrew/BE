"""RCA 그래프 전체 실행 (대본 모델 + 합성 컨텍스트 + 실제 툴·통계)."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from langgraph.graph import START, StateGraph

from app.agents.rca import screening as screening_module
from app.agents.rca.graph import build_rca_graph
from app.agents.rca.nodes import gather
from app.agents.rca.progress_text import MAX_TEXT
from app.agents.rca.state import CONTEXT_KEY, RcaState
from app.core.exceptions import StatsInputError
from app.core.llm_models import ModelTask
from app.schemas.investigation import InvestigationContext
from app.schemas.rca import PHASE_LABELS
from app.schemas.rca_agent import (
    AssessmentDraft,
    AssessmentDraftList,
    CauseGroupDraft,
    CauseGroupDraftList,
    FiveWhyDraft,
    HypothesisDraft,
    HypothesisDraftList,
    ReportDraft,
    WhyDraft,
    WhyEvidenceDraft,
)
from tests.agents.rca.fake_model import ScriptedModel, hypothesis_code, tool_results
from tests.agents.routing import RoutingProbe
from tests.agents.tools.conftest import N_ROWS, make_context

pytestmark = pytest.mark.anyio

# 합성 컨텍스트의 6M: 자재(api_water), 방법(setup_duration_min, trial_run_count),
# 설비(setup_stop_min, ejection_max). 측정·인력·환경은 데이터 없음 → 자리 가설.
# 코드는 6M 표시 순서(자재, 방법, 측정, 설비, 인력, 환경)로 매겨진다.
H_MATERIAL, H_METHOD, H_MEASURE, H_MACHINE, H_MAN, H_ENV = (f"H{i}" for i in range(1, 7))

HYPOTHESES = HypothesisDraftList(
    hypotheses=[
        HypothesisDraft(
            category_6m="방법",
            title="셋업 장기화",
            statement="셋업이 길어져 셋업 폐기가 늘었다",
            key_variables=["setup_duration_min", "없는 변수"],
            key_value="212분",
        ),
        HypothesisDraft(
            category_6m="자재",
            title="주성분 로트 205",
            statement="로트 205의 수분이 달라 수율이 낮았다",
            key_variables=["주성분 수분"],  # 화면 이름도 변수로 해석된다
            key_value="205 로트",
        ),
        HypothesisDraft(
            category_6m="설비",
            title="셋업 중 정지",
            statement="셋업 중 203분 정지로 셋업이 길어졌다",
            key_variables=["setup_stop_min"],
            key_value="203분",
        ),
    ]
)


def _tool_turn(code: str, messages: list[BaseMessage]) -> AIMessage:
    if tool_results(messages):
        return AIMessage(content="조사 끝")
    variables = {H_METHOD: ["setup_duration_min"], H_MATERIAL: ["api_water"]}.get(
        code, ["setup_stop_min"]
    )
    return AIMessage(
        content="",
        tool_calls=[
            {
                "name": "compare_to_usual",
                "args": {"variables": variables},
                "id": f"call_{code}",
                "type": "tool_call",
            }
        ],
    )


def _five_why(messages: list[BaseMessage]) -> FiveWhyDraft:
    code = hypothesis_code(messages)
    return FiveWhyDraft(
        whys=[
            WhyDraft(
                question="왜 수율이 96.5%인가",
                answer="셋업 폐기가 많음",
                confirmation="확인",
                evidence=[
                    WhyEvidenceDraft(kind="stat", tool_call_id=f"call_{code}", summary="z=20")
                ],
            ),
            WhyDraft(
                question="왜 셋업 폐기가 많았나",
                answer="시작 설정값이 안 맞음",
                confirmation="확인",  # 없는 호출 ID → 추정으로 내려가야 한다
                evidence=[WhyEvidenceDraft(kind="stat", tool_call_id="bogus", summary="추론")],
            ),
        ],
        stop_reason="설정값 기록 없음",
        verdict="supported",
    )


def _assessments(_: list[BaseMessage]) -> AssessmentDraftList:
    return AssessmentDraftList(
        assessments=[
            AssessmentDraft(hypothesis_code=code, review_status=status, rationale=why)
            for code, status, why in [
                (H_METHOD, "채택", "셋업 212분"),
                (H_MACHINE, "채택", "정지 203분"),
                (H_MATERIAL, "보류", "수분 평소"),
                (H_MAN, "채택", "야간 작업"),  # 데이터가 없는데 채택 → 가드가 미확인으로
            ]
        ]
    )


def _model() -> ScriptedModel:
    return ScriptedModel(
        structured={
            HypothesisDraftList: lambda _: HYPOTHESES,
            FiveWhyDraft: _five_why,
            CauseGroupDraftList: lambda _: CauseGroupDraftList(
                groups=[
                    CauseGroupDraft(
                        hypothesis_codes=[H_METHOD, H_MACHINE, "H99"],
                        title="셋업 장기화",
                        cause_desc="셋업 중 정지로 셋업이 212분으로 길어져 폐기가 늘었다",
                    )
                ]
            ),
            AssessmentDraftList: _assessments,
            ReportDraft: lambda _: ReportDraft(
                observed_problem="Batch 851 타정 수율 96.506%",
                investigation_scope="비교 129배치",
                five_why="R1 셋업 장기화",
                other_hypotheses="자재 보류",
                limitations="환경 기록 없음",
            ),
        },
        tool_turn=_tool_turn,
    )


async def _run(
    model: ScriptedModel, ctx: InvestigationContext | None = None
) -> tuple[dict[str, Any], list[Any]]:
    graph = build_rca_graph(lambda _name: model)
    events: list[Any] = []
    final: dict[str, Any] = {}
    async for mode, event in graph.astream(
        {CONTEXT_KEY: ctx or make_context()},
        config={"configurable": {"model": "fake"}},
        stream_mode=["custom", "values"],
    ):
        if mode == "custom":
            events.append(event.content[0])
        else:
            final = event
    return final, events


async def test_each_llm_call_uses_its_task_model() -> None:
    """RCA 노드 6곳이 자기 작업의 모델을 요청하고 `task:` tag를 붙인다."""
    probe = RoutingProbe(_model())

    await build_rca_graph(probe.factory).ainvoke({CONTEXT_KEY: make_context()}, probe.config())

    expected = {
        ModelTask.RCA_HYPOTHESIZE,
        ModelTask.RCA_FIVE_WHY_INVESTIGATE,
        ModelTask.RCA_FIVE_WHY_CONCLUDE,
        ModelTask.RCA_CONSOLIDATE,
        ModelTask.RCA_PRIORITIZE,
        ModelTask.RCA_DRAFT,
    }
    assert probe.requested == expected
    assert probe.tagged == {str(t) for t in expected}


async def test_rca_graph_end_to_end() -> None:
    model = _model()
    state, events = await _run(model)
    result = state["result"]

    # 6M 칸 6개, 코드 순서 = 6M 표시 순서
    by_code = {h.code: h for h in result.hypotheses}
    assert [by_code[f"H{i}"].category_6m for i in range(1, 7)] == [
        "자재",
        "방법",
        "측정",
        "설비",
        "인력",
        "환경",
    ]
    assert by_code[H_METHOD].key_variables == ["setup_duration_min"]
    assert by_code[H_MATERIAL].key_variables == ["api_water"]

    # 근거 규칙: 실제 툴 호출을 가리킨 Why만 확인, 가짜 ID는 추정 + domain
    whys = by_code[H_METHOD].whys
    assert [w.confirmation for w in whys] == ["확인", "추정"]
    assert whys[0].evidence[0].tool == "compare_to_usual"
    assert whys[0].evidence[0].variables == ["setup_duration_min"]
    assert whys[1].evidence[0].kind == "domain"
    assert by_code[H_METHOD].stop_reason == "설정값 기록 없음"

    # 판정·우선순위: 셋업이 R1, 같은 그룹의 설비는 점수 미달로 보류지만 R1에 묶임
    assert by_code[H_METHOD].review_status == "채택"
    assert by_code[H_METHOD].cause_label == "R1"
    assert by_code[H_METHOD].priority == 1
    assert by_code[H_MACHINE].review_status == "보류"
    assert by_code[H_MACHINE].cause_label == "R1"
    assert by_code[H_MAN].review_status == "미확인"
    assert by_code[H_ENV].review_status == "미확인"
    assert sorted(h.priority for h in result.hypotheses) == list(range(1, 7))

    [root] = result.root_causes
    assert root.label == "R1"
    assert root.primary_code == H_METHOD
    assert root.hypothesis_codes == [H_METHOD, H_MACHINE]

    # 근거 자료: (출처, 항목) 중복 없음, 영향을 준 인자는 1부터 연속
    keys = [(r.source_system, r.data_item) for r in result.evidence_rows]
    assert len(keys) == len(set(keys))
    orders = sorted(r.factor_order for r in result.evidence_rows if r.factor_order)
    assert orders == list(range(1, len(orders) + 1))
    assert orders and len(orders) <= 6
    setup_row = next(r for r in result.evidence_rows if r.variable_name == "setup_duration_min")
    assert setup_row.factor_order == 1
    assert setup_row.related_causes == "R1"
    assert setup_row.current_value == "212분"

    # 유사 사례: 같은 주성분 로트 205를 쓴 850
    assert any(c.batch_no == "850" for c in result.similar_cases)

    # 담당부서: LLM이 쓰지 않고 발생보고서의 관할 부서를 그대로
    assert result.department == "타정 공정팀"

    # 진행 이벤트: 단계마다 시작(지금 하는 일) → 완료(한 일). 6단계는 순위 → 보고서
    order = [(e["stage"], e["data"]["phase"], e["data"]["event"]) for e in events]
    assert order[:6] == [
        (1, "compare", "start"),
        (1, "compare", "done"),
        (1, "train", "start"),
        (1, "train", "done"),
        (2, "hypothesize", "start"),
        (2, "hypothesize", "done"),
    ]
    assert sorted(order[6:18]) == sorted([(3, "five_why", "start"), (3, "five_why", "done")] * 6)
    assert order[18:] == [
        (4, "relate", "start"),
        (4, "relate", "done"),
        (5, "consolidate", "start"),
        (5, "consolidate", "done"),
        (6, "prioritize", "start"),
        (6, "prioritize", "done"),
        (6, "draft", "start"),
        (6, "draft", "done"),
    ]
    # 시작 문구 = 지금 하는 일 (5 Why는 서비스가 개수로 채운다), 2·6단계 시작에는 cells가 없다
    starts = {e["data"]["phase"]: e for e in events if e["data"]["event"] == "start"}
    for phase in ("compare", "train", "hypothesize", "relate", "consolidate", "prioritize"):
        assert starts[phase]["text"] == PHASE_LABELS[phase]
    assert "cells" not in starts["hypothesize"]["data"]
    assert "cells" not in starts["prioritize"]["data"]

    # 완료 문구의 숫자 = 이 실행의 분석 결과
    screening = state["screening"]
    done = {e["data"]["phase"]: e for e in events if e["data"]["event"] == "done"}
    n_outliers = sum(d.outlier for d in screening.deviations)
    assert done["compare"]["text"] == (
        f"과거 {screening.n_reference_batches}배치와 비교: "
        f"{len(screening.deviations)}개 항목 중 {n_outliers}개가 평소와 달라요"
    )
    fit = screening.model
    assert fit is not None and fit.n_rows == N_ROWS
    assert done["train"]["text"].startswith(
        f"모델 학습 완료({fit.n_rows}배치, 항목 {fit.n_variables}개): 영향이 큰 항목은 "
    )
    assert done["train"]["text"].endswith("(참고용)") == fit.for_reference
    assert done["hypothesize"]["text"] == "원인 가설 6개를 세웠어요"
    tested = done["relate"]["data"]["n_tested"]
    assert tested > 0
    assert done["relate"]["text"] == (
        f"통계 검정: 항목 {tested}개 중 {done['relate']['data']['n_significant']}개가 "
        "수율과 유의한 관계예요"
    )
    assert done["consolidate"]["text"] == "가설 3개를 원인 후보 2개로 묶었어요"
    assert done["prioritize"]["text"] == "유력한 원인 1개를 찾았어요: R1 셋업 장기화"
    assert done["draft"]["text"] == "조사 보고서 초안을 작성했어요"

    # 5 Why 결과별 문구 (데이터 없는 범주는 이름을 겹치지 않는다)
    why_texts = {
        e["data"]["hypothesis_code"]: e["text"]
        for e in events
        if e["data"]["phase"] == "five_why" and e["data"]["event"] == "done"
    }
    assert why_texts[H_METHOD] == "5 Why, 방법 '셋업 장기화': 2단계 중 1단계를 근거로 확인했어요"
    assert why_texts[H_ENV] == "5 Why, 환경: 분석할 기록이 없어 확인하지 못했어요"
    assert why_texts[H_MAN] == "5 Why, 인력: 분석할 기록이 없어 확인하지 못했어요"
    assert all(len(e["text"]) <= MAX_TEXT for e in events)
    assert all("확정" not in e["text"] for e in events)

    # 6M별 playbook 툴 (데이터 없는 가설은 LLM을 부르지 않는다)
    assert "find_batches" in model.bound_tools[H_MATERIAL]
    assert "rank_factors" in model.bound_tools[H_METHOD]
    assert H_ENV not in model.bound_tools

    assert state["messages"][-1].content == result.summary


def _texts(events: list[Any], phase: str) -> list[str]:
    return [
        e["text"] for e in events if e["data"]["phase"] == phase and e["data"]["event"] == "done"
    ]


async def test_five_why_error_and_no_cause_texts() -> None:
    """5 Why 하나가 오류가 나도 분석은 끝까지 간다. 근거를 못 찾으면 원인 없음 문구."""

    def tool_turn(code: str, messages: list[BaseMessage]) -> AIMessage:
        if code == H_METHOD:
            raise RuntimeError("boom")
        return _tool_turn(code, messages)

    def unconfirmed(_: list[BaseMessage]) -> FiveWhyDraft:
        return FiveWhyDraft(
            whys=[WhyDraft(question="왜 수율이 낮았나", answer="모름", confirmation="추정")],
            stop_reason="근거 없음",
            verdict="insufficient",
        )

    model = _model()
    model.tool_turn = tool_turn
    model.structured[FiveWhyDraft] = unconfirmed
    state, events = await _run(model)

    whys = {
        e["data"]["hypothesis_code"]: (e["text"], e["data"]["outcome"])
        for e in events
        if e["data"]["phase"] == "five_why" and e["data"]["event"] == "done"
    }
    assert whys[H_METHOD] == ("5 Why, 방법: 오류가 나서 확인하지 못했어요", "error")
    assert whys[H_MATERIAL] == (
        "5 Why, 자재 '주성분 로트 205': 근거를 찾지 못했어요",
        "unconfirmed",
    )
    assert _texts(events, "prioritize") == ["근거가 충분한 원인을 찾지 못했어요"]
    assert state["result"].root_causes == []
    assert _texts(events, "draft") == ["조사 보고서 초안을 작성했어요"]


def _shrink(ctx: InvestigationContext, n: int) -> InvestigationContext:
    """최근 n배치만 남긴 컨텍스트 (마지막 행이 조사 배치)."""
    table = ctx.table.model_copy(
        update={
            "row_ids": ctx.table.row_ids[-n:],
            "features": {k: v[-n:] for k, v in ctx.table.features.items()},
        }
    )
    scope = ctx.scope.model_copy(update={"n_reference_batches": n - 1})
    return ctx.model_copy(update={"table": table, "scope": scope})


async def _gather_events(ctx: InvestigationContext) -> tuple[dict[str, Any], list[Any]]:
    builder = StateGraph(RcaState)
    builder.add_node("gather", gather)
    builder.add_edge(START, "gather")
    graph = builder.compile()
    events: list[Any] = []
    final: dict[str, Any] = {}
    async for mode, event in graph.astream({CONTEXT_KEY: ctx}, stream_mode=["custom", "values"]):
        if mode == "custom":
            events.append(event.content[0])
        else:
            final = event
    return final, events


async def test_model_for_reference_when_few_batches() -> None:
    """학습 30배치 미만이면 모델 학습 문구 끝에 '(참고용)'."""
    state, events = await _gather_events(_shrink(make_context(), 14))
    fit = state["screening"].model
    assert (fit.n_rows, fit.for_reference) == (14, True)
    [text] = _texts(events, "train")
    assert text.startswith(f"모델 학습 완료(14배치, 항목 {fit.n_variables}개)")
    assert text.endswith(" (참고용)")
    assert _texts(events, "compare")[0].startswith("과거 13배치와 비교: ")


async def test_model_skipped_when_training_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """모델을 학습하지 못해도(StatsInputError) 1단계는 끝나고 다음 단계로 간다."""

    async def fail(*_: Any, **__: Any) -> dict[str, Any]:
        raise StatsInputError("학습 행이 부족합니다")

    monkeypatch.setattr(screening_module.analysis, "rank_factors", fail)
    state, events = await _gather_events(make_context())
    assert state["screening"].model is None
    assert state["screening"].importance_ranks == {}
    assert _texts(events, "train") == ["데이터가 부족해 모델 학습을 건너뛰었어요"]
