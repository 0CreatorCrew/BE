"""CAPA 프롬프트 — 조치 방향(현장 행동·작업 방식), SOP 우선, 판정 규칙. LLM 없이 문자열만 본다."""

from app.agents.capa import prompts
from app.agents.capa.evaluation import MAX_EVAL_BATCHES
from app.agents.capa.verify import Sources, flag_unsupported_numbers
from app.agents.capa.verify import _values as verify_values
from app.schemas.capa_agent import DRAFT, EVAL, PLAN, CapaCause, CapaTask

CAUSE = CapaCause(
    cause_no=1,
    category_6m="방법",
    cause_desc="용기 개방 18.2분이 습기 노출을 늘렸을 가능성이 있다. 인과는 확정할 수 없다.",
    adoption_evidence="개방 18.2분(z=9.384)",
)


def _task(stage: str = DRAFT, action_type: str = "시정조치") -> CapaTask:
    return CapaTask(cause_no=1, action_type=action_type, stage=stage)


def test_draft_and_plan_can_search_sop_but_evaluation_cannot() -> None:
    assert "search_sop" in prompts.research_tools(DRAFT)
    assert "search_sop" in prompts.research_tools(PLAN)
    assert "search_sop" not in prompts.research_tools(EVAL)


def test_draft_and_plan_read_the_trial_values_of_this_batch() -> None:
    # 개방/밀폐 비교시험은 이 배치에서 직접 잰 값이라 CA·PA 근거로 인용하게 한다.
    for stage in (DRAFT, PLAN):
        assert "get_batch_values" in prompts.research_tools(stage)
        assert prompts.TRIAL_NOTE in prompts.research_system(_task(stage=stage), max_tool_calls=6)
        assert prompts.TRIAL_NOTE in prompts.task_message(CAUSE, _task(stage=stage), [])
    assert prompts.TRIAL_NOTE not in prompts.research_system(_task(stage=EVAL), max_tool_calls=6)
    assert prompts.TRIAL_NOTE not in prompts.task_message(CAUSE, _task(stage=EVAL), [])


def test_research_looks_at_sop_first() -> None:
    system = prompts.research_system(_task(), max_tool_calls=6)
    assert system.index("search_sop") < system.index("search_regulation")
    assert prompts.TERMS_NOTE in system


def test_actions_target_the_cause_not_only_records() -> None:
    for action_type, kind in (("시정조치", "현장 행동"), ("예방조치", "바꾸는 작업 방식")):
        message = prompts.task_message(CAUSE, _task(action_type=action_type), [])
        assert kind in message
        assert "기록 추가만으로 된 조치는 쓰지 마세요" in message
        assert "남길 기록" not in message


def test_hedged_cause_is_still_the_target_and_sop_terms_are_mapped() -> None:
    message = prompts.task_message(CAUSE, _task(), [])
    assert prompts.CAUSE_NOTE in message
    assert prompts.CASE_NOTE in message
    assert "'치핑'은 이 데이터의 '선별 불량'" in message


def test_evaluation_draft_gets_no_drafting_guidance() -> None:
    message = prompts.task_message(CAUSE, _task(stage=EVAL), [])
    assert prompts.CAUSE_NOTE not in message


def test_plan_states_the_deterministic_rule_and_its_numbers_are_inputs() -> None:
    message = prompts.task_message(CAUSE, _task(stage=PLAN), [])
    assert prompts.EVAL_RULE in message
    assert f"최대 {MAX_EVAL_BATCHES}개" in prompts.EVAL_RULE
    # 규칙 문장은 수치 검증 입력이라 계획에 그 수를 옮겨 써도 Agent 제안 수치가 아니다
    allowed = verify_values(prompts.evaluation_lines(_task(stage=PLAN)))
    text = f"조치 후 최대 {MAX_EVAL_BATCHES}개 배치의 수율"
    assert flag_unsupported_numbers(text, allowed) == text
    assert prompts.conclude_message(Sources(), None)
