"""LangChain 메시지 ↔ API ChatMessage 변환, 툴 호출 루프 메시지 도우미 (RCA·Chat 공용)."""

from collections.abc import Sequence
from typing import Any, cast

from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.messages import ChatMessage as LangchainChatMessage

from app.schemas.agent import ChatMessage, ToolCall

type MessageContent = str | list[str | dict[str, Any]]


def convert_message_content_to_string(content: MessageContent) -> str:
    if isinstance(content, str):
        return content
    text: list[str] = []
    for item in content:
        if isinstance(item, str):
            text.append(item)
        elif item.get("type") == "text":
            text.append(item["text"])
    return "".join(text)


def remove_tool_calls(content: MessageContent) -> MessageContent:
    if isinstance(content, str):
        return content
    # Anthropic 등 일부 모델은 tool_use를 content item으로 스트리밍한다.
    return [item for item in content if isinstance(item, str) or item.get("type") != "tool_use"]


def langchain_to_chat_message(message: BaseMessage) -> ChatMessage:
    match message:
        case HumanMessage():
            return ChatMessage(
                type="human", content=convert_message_content_to_string(message.content)
            )
        case AIMessage():
            return ChatMessage(
                type="ai",
                content=convert_message_content_to_string(message.content),
                tool_calls=cast(list[ToolCall], message.tool_calls),
                response_metadata=message.response_metadata,
            )
        case ToolMessage():
            return ChatMessage(
                type="tool",
                content=convert_message_content_to_string(message.content),
                tool_call_id=message.tool_call_id,
            )
        case LangchainChatMessage() if message.role == "custom":
            return ChatMessage(
                type="custom",
                content="",
                custom_data=cast(dict[str, Any], message.content[0]),
            )
        case _:
            raise ValueError(f"Unsupported message type: {message.__class__.__name__}")


def answered_messages(messages: Sequence[AnyMessage]) -> list[AnyMessage]:
    """응답(ToolMessage)이 없는 tool_calls를 가진 AIMessage를 뺀다 (툴 호출 한도로 멈춘 경우)."""
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    result = []
    for m in messages:
        if isinstance(m, AIMessage) and m.tool_calls:
            if any(c["id"] not in answered for c in m.tool_calls):
                continue
        result.append(m)
    return result


def tool_call_log(messages: Sequence[AnyMessage]) -> dict[str, dict[str, Any]]:
    """tool_call_id → {id, name, args, error, content}. 응답이 있는 호출만, 호출 순서대로."""
    calls: dict[str, dict[str, Any]] = {}
    for m in messages:
        if isinstance(m, AIMessage):
            for c in m.tool_calls:
                calls[c["id"]] = {"id": c["id"], "name": c["name"], "args": c["args"]}
    log: dict[str, dict[str, Any]] = {}
    for m in messages:
        if isinstance(m, ToolMessage) and m.tool_call_id in calls:
            log[m.tool_call_id] = {
                **calls[m.tool_call_id],
                "error": m.status == "error",
                "content": m.content,
            }
    return log
