"""질문자 역할·내 처리 대기 — 역할별 할 일과 프롬프트 관점 (DB·LLM 없음)."""

import json

import pytest

from app.agents.chat import prompts
from app.schemas.auth import UserProfile
from app.schemas.chat_agent import ChatPlan
from app.services import report_workflow as wf
from app.services.chat_service import my_tasks
from tests.agents.chat.conftest import run_chat
from tests.agents.chat.fake_model import ScriptedChatModel, call, one_call, tool_results

pytestmark = pytest.mark.anyio

ENGINEER = UserProfile(person_id=7, login_id="pro", person_name="김", role=wf.ROLE_ENGINEER)
QA = UserProfile(person_id=8, login_id="qa", person_name="이", role=wf.ROLE_QA)


def _row(batch: str, status: str, *, engineer_id: int = 7, qa_id: int = 8) -> dict:
    return {
        "incident_no": f"INC-{batch}",
        "batch_no": batch,
        "product_code": "13",
        "status": status,
        "engineer_id": engineer_id,
        "qa_id": qa_id,
    }


ROWS = [
    _row("851", wf.INCIDENT_DRAFT),
    _row("852", wf.RCA_REVIEW),
    _row("853", wf.RCA_WRITING, engineer_id=99),  # 다른 엔지니어 담당
    _row("717", wf.CLOSED),
]


def test_tasks_follow_role_cards_and_assignee() -> None:
    engineer = my_tasks(ENGINEER, ROWS)
    qa = my_tasks(QA, ROWS)

    assert [(t["task"], t["batch_no"]) for t in engineer["tasks"]] == [("발생보고서 확인", "851")]
    assert [(t["task"], t["batch_no"]) for t in qa["tasks"]] == [("RCA 보고서 검토 대기", "852")]
    assert engineer["role"] == wf.ROLE_ENGINEER


def test_user_without_role_has_no_tasks() -> None:
    profile = UserProfile(person_id=7, login_id="x", person_name=None, role=None)
    assert my_tasks(profile, ROWS) == {"role": None, "tasks": []}


def test_role_changes_answer_view_not_data() -> None:
    assert "공정 엔지니어" in prompts.role_note(wf.ROLE_ENGINEER)
    assert "품질 담당자" in prompts.role_note(wf.ROLE_QA)
    assert prompts.role_note(None) == ""
    assert "조회 끝" in prompts.agent_system(8, wf.ROLE_QA)


async def test_my_tasks_question_reads_tasks_of_the_asker() -> None:
    seen: list[dict] = []

    def turn(messages):
        if results := tool_results(messages):
            seen.append(json.loads(results[0].content))
        return one_call(lambda _t: call("get_my_tasks", {}))(messages)

    model = ScriptedChatModel(ChatPlan(intent="report", batch_ref="none"), turn)

    run = await run_chat(
        model,
        None,
        "내가 처리할 보고서 있어?",
        asker_role=wf.ROLE_QA,
        my_tasks=my_tasks(QA, ROWS),
    )

    assert "get_my_tasks" in model.bound_tools
    [body] = seen
    assert (body["role"], body["n_tasks"]) == (wf.ROLE_QA, 1)
    assert body["tasks"][0]["incident_no"] == "INC-852"
    assert run.result.intent == "report"
