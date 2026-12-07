"""SSE(`text/event-stream`) 응답 형식. api 레이어 공용.

SSE는 HTTP 표현 형식이라 api 레이어에서만 만든다.
- agents: 진행·답변을 `app.agents.progress`(`emit_step`·`emit_answer`)로 낼 뿐 SSE를 모른다.
- services: 이벤트 스키마(Pydantic)만 내보낸다. SSE 문자열·헤더를 만들지 않는다.
- api 라우터: 이 모듈로 직렬화한다. 라우터끼리 SSE 도우미를 import하지 않는다.

```python
return sse.sse_response(_lines(events))           # 헤더·media type 포함
yield sse.data(event)                             # data: {...}
yield sse.event("delta", event)                   # event: delta / data: {...}
```
"""

from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

MEDIA_TYPE = "text/event-stream"
# 프록시(nginx 등)가 버퍼링하거나 캐시하면 이벤트가 몰려서 도착한다.
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
SSE_RETRY_MS = 3000

DONE = "data: [DONE]\n\n"
PING = ": ping\n\n"


def _payload(payload: BaseModel | str) -> str:
    return payload.model_dump_json() if isinstance(payload, BaseModel) else payload


def _data_lines(text: str) -> str:
    # SSE에서 data 값에 줄바꿈이 있으면 줄마다 data: 를 붙여야 한다.
    return "".join(f"data: {line}\n" for line in text.split("\n"))


def data(payload: BaseModel | str) -> str:
    """이름 없는 이벤트 한 건 (`data: ...`). EventSource의 onmessage로 받는다."""
    return f"{_data_lines(_payload(payload))}\n"


def event(name: str, payload: BaseModel | str, *, id: str | int | None = None) -> str:
    """이름 있는 이벤트 한 건 (`event: name` + `data: ...`). addEventListener(name)로 받는다.

    `id`를 주면 `id:` 줄을 붙인다. EventSource가 재연결할 때 마지막 id를 `Last-Event-ID`
    헤더로 보내므로, 서버는 그 뒤의 이벤트부터 다시 보낼 수 있다.
    """
    head = f"id: {id}\n" if id is not None else ""
    return f"{head}event: {name}\n{_data_lines(_payload(payload))}\n"


def retry(ms: int = SSE_RETRY_MS) -> str:
    """재연결 대기 시간(ms). 스트림 맨 앞에 한 번."""
    return f"retry: {ms}\n\n"


def response_doc(description: str) -> dict[int | str, dict[str, Any]]:
    """라우트 `responses=`용 OpenAPI 문서."""
    return {
        status.HTTP_200_OK: {
            "description": description,
            "content": {MEDIA_TYPE: {"schema": {"type": "string"}}},
        }
    }


def sse_response(lines: AsyncIterator[str]) -> StreamingResponse:
    return StreamingResponse(lines, media_type=MEDIA_TYPE, headers=SSE_HEADERS)


async def snapshots[S](
    events: AsyncIterator[S | None],
    to_event: Callable[[S], BaseModel],
    finished: Callable[[S], bool],
) -> AsyncIterator[str]:
    """진행 스냅샷 구독(RCA·CAPA) → `retry` · `data: <스냅샷>` … `[DONE]`. `None`은 `: ping`."""
    yield retry()
    async for snapshot in events:
        if snapshot is None:
            yield PING
            continue
        yield data(to_event(snapshot))
        if finished(snapshot):
            yield DONE
