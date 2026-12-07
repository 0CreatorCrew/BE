"""에이전트 진행 단계 알림 (RCA 화면 4 "RCA Agent가 분석하는 중", CAPA "분석 중").

그래프 노드 안에서 `emit_step(stage, text, **data)`를 부르면
- stream 모드: custom 이벤트로 나가 `AgentService`가 SSE `message`(type="custom")로 전달한다.
- invoke 모드 등 custom 스트림을 안 받는 경우: 아무 일도 하지 않는다.
돌려받은 `AgentStep`을 노드가 state에 쌓아 두면, 서비스가 실행이 끝난 뒤
rca_agent_run.steps 등에 저장할 수 있다.

내용(값·변수명)은 화면용이라 SSE로는 나가지만 **로그에는 남기지 않는다**.
"""

from datetime import UTC, datetime
from typing import Any

from langchain_core.messages import ChatMessage
from langgraph.config import get_stream_writer

from app.schemas.investigation import AgentStep

CUSTOM_TYPE = "agent_step"
ANSWER_DELTA_TYPE = "answer_delta"
SKIP_STREAM_TAG = "skip_stream"
"""LLM 호출에 `.with_config(tags=[SKIP_STREAM_TAG])`를 붙이면 그 토큰은 답변으로 나가지 않는다.
구조화 출력·툴 루프처럼 사용자에게 보일 답이 아닌 호출에 붙인다 (AgentService가 거른다)."""


def emit_step(stage: int, text: str, **data: Any) -> AgentStep:
    """그래프 노드(또는 툴) 실행 중에만 호출한다."""
    step = AgentStep(stage=stage, text=text, at=datetime.now(UTC), data=data)
    writer = get_stream_writer()
    # AgentService는 custom 이벤트를 LangChain 메시지로 받아 ChatMessage(type="custom")로 바꾼다.
    writer(
        ChatMessage(role="custom", content=[{"type": CUSTOM_TYPE, **step.model_dump(mode="json")}])
    )
    return step


def emit_answer(text: str) -> None:
    """LLM 토큰이 아닌 답(확인 질문, 결정적 안내 문장)을 답변 조각으로 내보낸다.

    물어보기 서비스가 SSE `delta`로 전달한다. 그래프 노드 실행 중에만 호출한다.
    """
    writer = get_stream_writer()
    writer(ChatMessage(role="custom", content=[{"type": ANSWER_DELTA_TYPE, "text": text}]))
