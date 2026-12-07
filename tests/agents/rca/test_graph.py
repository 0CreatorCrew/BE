"""RCA 그래프 전체 실행 (대본 모델 + 합성 컨텍스트 + 실제 툴·통계)."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage

from app.agents.rca.graph import build_rca_graph
from app.agents.rca.state import CONTEXT_KEY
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
from tests.agents.tools.conftest import make_context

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


async def _run(model: ScriptedModel) -> tuple[dict[str, Any], list[Any]]:
    graph = build_rca_graph(lambda _name: model)
    events: list[Any] = []
    final: dict[str, Any] = {}
    async for mode, event in graph.astream(
        {CONTEXT_KEY: make_context()},
        config={"configurable": {"model": "fake"}},
        stream_mode=["custom", "values"],
    ):
        if mode == "custom":
            events.append(event.content[0])
        else:
            final = event
    return final, events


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

    # 진행 단계: 1→2→3(가설마다 start·done)→4→5→6
    stages = [e["stage"] for e in events]
    assert stages[:2] == [1, 2]
    assert stages[-3:] == [4, 5, 6]
    assert stages.count(3) == 2 * 6
    assert events[1]["text"] == "가설 세우기, 6개 남김"

    # 6M별 playbook 툴 (데이터 없는 가설은 LLM을 부르지 않는다)
    assert "find_batches" in model.bound_tools[H_MATERIAL]
    assert "rank_factors" in model.bound_tools[H_METHOD]
    assert H_ENV not in model.bound_tools

    assert state["messages"][-1].content == result.summary
