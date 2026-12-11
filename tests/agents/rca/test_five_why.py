"""5 Why 근거 검증과 가설 정규화 (결정적 부분)."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.messages import answered_messages
from app.agents.rca import prompts
from app.agents.rca.five_why import evidence_counts, verify_chain
from app.agents.rca.nodes import normalize_hypotheses
from app.agents.rca.screening import build_screening, format_value
from app.schemas.rca_agent import (
    MAX_HYPOTHESES,
    FiveWhyDraft,
    Hypothesis,
    HypothesisDraft,
    WhyDraft,
    WhyEvidenceDraft,
)
from tests.agents.tools.conftest import make_context

HYP = Hypothesis(code="H1", category_6m="방법", title="셋업", statement="셋업", key_variables=[])


def _call(call_id: str, name: str, args: dict) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}]
    )


def _why(*evidence: WhyEvidenceDraft) -> WhyDraft:
    return WhyDraft(question="왜", answer="답", confirmation="확인", evidence=list(evidence))


def test_verify_chain_accepts_only_successful_tool_calls() -> None:
    doc = {
        "results": [
            {
                "chunk_id": "c-9",
                "evidence": {
                    "kind": "document",
                    "label": "GMP",
                    "ref": "c-9",
                    "location": "제10조",
                },
            }
        ]
    }
    messages = [
        HumanMessage("[가설 H1]"),
        _call("ok", "get_batch_records", {"batch_nos": ["851"]}),
        ToolMessage(content="{}", tool_call_id="ok", name="get_batch_records"),
        _call("err", "compare_to_usual", {"variables": ["x"]}),
        ToolMessage(content="bad", tool_call_id="err", name="compare_to_usual", status="error"),
        _call("doc", "search_regulation", {"query": "셋업"}),
        ToolMessage(content=json.dumps(doc), tool_call_id="doc", name="search_regulation"),
    ]
    draft = FiveWhyDraft(
        whys=[
            _why(WhyEvidenceDraft(kind="record", tool_call_id="ok", summary="정지 사유 없음")),
            _why(WhyEvidenceDraft(kind="stat", tool_call_id="err", summary="오류난 호출")),
            _why(WhyEvidenceDraft(kind="stat", tool_call_id="doc", summary="c-9 조항")),
            _why(WhyEvidenceDraft(kind="domain", summary="경험상")),
            _why(),
            _why(),  # 6번째는 잘린다
        ],
        verdict="supported",
    )

    chain = verify_chain(HYP, draft, messages)

    assert [w.seq for w in chain.whys] == [1, 2, 3, 4, 5]
    assert [w.confirmation for w in chain.whys] == ["확인", "추정", "확인", "추정", "추정"]
    record = chain.whys[0].evidence[0]
    assert (record.kind, record.tool, record.batches) == ("record", "get_batch_records", ["851"])
    assert chain.whys[1].evidence[0].kind == "domain"
    document = chain.whys[2].evidence[0]
    assert document.kind == "document"  # LLM이 kind를 stat으로 써도 툴 이름으로 정한다
    assert document.ref.location == "제10조"
    assert chain.tools_used == ["get_batch_records", "compare_to_usual", "search_regulation"]
    # 근거 인정률 지표: 데이터·문서로 인용한 3건 중 오류 호출을 가리킨 1건이 domain으로 내려감
    assert evidence_counts(draft, chain) == {
        "whys": 5,
        "confirmed_whys": 2,
        "cited": 3,
        "accepted": 2,
        "downgraded": 1,
    }


def test_literature_alone_does_not_confirm_why() -> None:
    # 논문은 일반 메커니즘이라 이 배치의 사실이 아니다: 근거로는 붙지만 확인은 데이터 툴로만.
    paper = {
        "results": [
            {
                "chunk_id": "REASON-p3-2",
                "evidence": {
                    "kind": "document",
                    "label": "논문: Moisture Behavior (Koumbogle)",
                    "ref": "REASON-p3-2",
                    "location": "PDF 3쪽",
                },
            }
        ]
    }
    messages = [
        HumanMessage("[가설 H1]"),
        _call("lit", "search_literature", {"query": "moisture tableting"}),
        ToolMessage(content=json.dumps(paper), tool_call_id="lit", name="search_literature"),
        _call("ok", "compare_to_usual", {"variables": ["ipc_powder_room_rh"]}),
        ToolMessage(content="{}", tool_call_id="ok", name="compare_to_usual"),
    ]
    draft = FiveWhyDraft(
        whys=[
            _why(WhyEvidenceDraft(kind="document", tool_call_id="lit", summary="수분 흡착")),
            _why(
                WhyEvidenceDraft(kind="stat", tool_call_id="ok", summary="습도 62%, 평소 45%"),
                WhyEvidenceDraft(kind="document", tool_call_id="lit", summary="수분 흡착"),
            ),
        ],
        verdict="supported",
    )

    chain = verify_chain(HYP, draft, messages)

    assert [w.confirmation for w in chain.whys] == ["추정", "확인"]
    assert chain.n_confirmed == 1
    paper_evidence = chain.whys[0].evidence[0]
    assert (paper_evidence.kind, paper_evidence.tool) == ("document", "search_literature")
    assert paper_evidence.ref.label == "논문: Moisture Behavior (Koumbogle)"
    assert paper_evidence.ref.location == "PDF 3쪽"


@pytest.mark.parametrize(
    ("category", "has_literature"),
    [
        ("환경", True),
        ("자재", True),
        ("측정", True),
        ("설비", False),
        ("방법", False),
        ("인력", False),
    ],
)
def test_literature_tool_only_for_moisture_related_categories(
    category: str, has_literature: bool
) -> None:
    # 논문(capa_reason)은 습도·수분·부형제만 다뤄 무관한 가설에 근거로 붙지 않게 한다.
    tools = prompts.playbook_tools(category)

    assert ("search_literature" in tools) is has_literature
    assert "search_regulation" in tools


def test_unanswered_tool_calls_are_dropped_before_conclude() -> None:
    messages = [
        HumanMessage("[가설 H1]"),
        _call("a", "list_variables", {}),
        ToolMessage(content="{}", tool_call_id="a", name="list_variables"),
        _call("b", "rank_factors", {}),  # 한도 초과로 실행 안 됨
    ]
    assert [type(m).__name__ for m in answered_messages(messages)] == [
        "HumanMessage",
        "AIMessage",
        "ToolMessage",
    ]


@pytest.mark.anyio
async def test_normalize_hypotheses_fills_six_cells_and_caps() -> None:
    ctx = make_context()
    screening = await build_screening(ctx)
    drafts = (
        [
            HypothesisDraft(
                category_6m="방법",
                title=f"방법 {i}",
                statement="s",
                key_variables=["setup_duration_min"],
            )
            for i in range(3)
        ]
        + [
            HypothesisDraft(category_6m="설비", title=f"설비 {i}", statement="s", key_variables=[])
            for i in range(2)
        ]
        + [
            HypothesisDraft(
                category_6m="자재", title="자재", statement="s", key_variables=["api_water"]
            ),
            HypothesisDraft(
                category_6m="자재", title="자재 2", statement="s", key_variables=["yield_pct"]
            ),  # 결과 변수는 원인 변수가 아니다
        ]
    )

    hypotheses = normalize_hypotheses(drafts, ctx, screening)

    assert len(hypotheses) == MAX_HYPOTHESES
    assert [h.code for h in hypotheses] == [f"H{i}" for i in range(1, 9)]
    assert {h.category_6m for h in hypotheses} == {"자재", "방법", "측정", "설비", "인력", "환경"}
    assert sum(h.category_6m == "방법" for h in hypotheses) == 2
    machine = [h for h in hypotheses if h.category_6m == "설비"]
    assert all(h.key_variables for h in machine)  # 데이터가 있으면 대표 변수로 채운다
    material_2 = next(h for h in hypotheses if h.title == "자재 2")
    # 결과 변수(yield_pct)는 버리고, 데이터가 있는 범주라 대표 변수로 채운다
    assert (material_2.key_variables, material_2.data_gap) == (["api_water"], None)
    env = next(h for h in hypotheses if h.category_6m == "환경")
    assert (env.data_gap, env.key_variables) == ("분석 데이터 없음", [])


def test_format_value() -> None:
    assert format_value(212.0, "분") == "212분"
    assert format_value(24254, "정") == "24,254정"
    assert format_value(3.51234, "%") == "3.512%"
    assert format_value(None, "분") is None


def test_confirmed_chain_rule_reaches_every_text_the_cause_comes_from() -> None:
    # 유보 문구는 Why 답·원인 서술(CAPA 근본원인)·채택 이유·보고서 네 곳에서 생긴다.
    rule = prompts.CONFIRMED_CHAIN_RULE
    texts = [
        prompts.five_why_system(HYP, 6),
        prompts.five_why_conclude([]),
        prompts.consolidate_prompt([]),
        prompts.prioritize_prompt([], 0.45),
        prompts.report_prompt({}),
    ]

    assert all(rule in text for text in texts)
