"""LangChain 메시지 ↔ API ChatMessage 변환."""

from typing import Any, cast

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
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
