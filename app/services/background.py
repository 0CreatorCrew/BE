"""요청보다 오래 도는 에이전트 실행(RCA·CAPA)의 공용 부품.

- `RunManager`: 워커 프로세스 안의 실행 태스크 (lifespan 종료 시 `cancel_all`)
- `step_from_event`: `AgentService.run_state(on_custom=…)` 이벤트 → 실행 기록 steps 원소
- `step_saver`·`finish_safely`·`run_fields`: 실행 기록(`*_agent_run`) 쓰기·응답 변환
- `watch_snapshots`: DB 진행 기록을 폴링하는 구독 (바뀔 때만 스냅샷, 유휴 시 `None`)
- `HEARTBEAT_SECONDS`·`MAX_STREAM_SECONDS`: 진행 구독 상수
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Database
from app.repositories.agent_run import AgentRunRepository
from app.schemas.investigation import AgentStep

logger = logging.getLogger(__name__)

type RunRepositoryFactory = Callable[[AsyncSession], AgentRunRepository]

# 진행 구독(SSE). 함수 안에서 모듈 값을 읽으므로 테스트에서 바꿀 수 있다.
HEARTBEAT_SECONDS = 15.0
"""변화가 없을 때 연결 유지 신호(`None`)를 내는 간격 (프록시·ALB idle 끊김 방지)."""
MAX_STREAM_SECONDS = 600.0
"""구독 한 번의 최대 시간. 지나면 끝나고 EventSource가 다시 연결한다 (스냅샷부터)."""


class RunManager:
    """워커 프로세스 안에서 도는 실행 태스크. 키(incident·RCA)마다 여러 개일 수 있다."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._tasks: dict[int, set[asyncio.Task[None]]] = {}

    def spawn(self, key: int, coro: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(coro, name=f"{self._name}:{key}")
        self._tasks.setdefault(key, set()).add(task)
        task.add_done_callback(lambda t: self._forget(key, t))

    def _forget(self, key: int, task: asyncio.Task[None]) -> None:
        tasks = self._tasks.get(key)
        if tasks is not None:
            tasks.discard(task)
            if not tasks:
                del self._tasks[key]

    async def wait(self, key: int) -> None:
        """테스트용. 새로 생긴 태스크까지 끝나길 기다린다. 예외는 실행 기록에 남으므로 삼킨다."""
        while tasks := list(self._tasks.get(key, ())):
            await asyncio.gather(*tasks, return_exceptions=True)

    async def cancel(self, key: int) -> None:
        """이 키의 실행을 취소하고 끝나길 기다린다 (이 워커에서 도는 것만)."""
        tasks = list(self._tasks.get(key, ()))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def cancel_all(self) -> None:
        """종료 시 남은 실행을 취소한다. 각 실행은 cancelled로 기록하고 끝난다."""
        tasks = [t for group in self._tasks.values() for t in group]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def step_from_event(event: Any) -> dict[str, Any] | None:
    """custom 스트림 이벤트(ChatMessage, content=[{type: agent_step, …}]) → steps 원소."""
    content = getattr(event, "content", None)
    if not isinstance(content, list) or not content or not isinstance(content[0], dict):
        return None
    step = {k: v for k, v in content[0].items() if k != "type"}
    return AgentStep.model_validate(step).model_dump(mode="json")


def step_saver(
    database: Database, repository: RunRepositoryFactory, run_id: uuid.UUID
) -> Callable[[Any], Awaitable[None]]:
    """`on_custom` 콜백: 진행 이벤트마다 짧은 트랜잭션으로 실행 기록 steps에 붙인다.
    기록 실패는 경고만 남긴다 (진행 기록 때문에 분석·작성 결과를 버리지 않는다)."""

    async def save(event: Any) -> None:
        step = step_from_event(event)
        if step is None:
            return
        try:
            async with database.transaction() as session:
                await repository(session).append_step(run_id, step)
        except Exception:
            logger.warning("run step not saved", extra={"error_type": "step_write"})

    return save


async def finish_safely(
    database: Database, repository: RunRepositoryFactory, run_id: uuid.UUID, status: str, text: str
) -> None:
    """실패·취소된 실행을 끝낸다. 여기서 또 실패해도 예외를 올리지 않는다 (만료 정리가 맡는다)."""
    step = {"stage": 0, "text": text, "data": {"event": status}}
    try:
        async with database.transaction() as session:
            await repository(session).finish_run(run_id, status, [step])
    except Exception:
        logger.exception("run status not saved", extra={"status": status})


def run_fields(run: Any, elapsed_sec: float | None = None) -> dict[str, Any]:
    """실행 기록 행(`RcaAgentRun`·`CapaAgentRun`) → 응답 `*Run`의 필드."""
    duration = None
    if run.finished_at is not None:
        duration = round((run.finished_at - run.started_at).total_seconds(), 1)
    return {
        "run_id": run.run_id,
        "run_no": run.run_no,
        "status": run.status,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "duration_sec": duration,
        "elapsed_sec": round(elapsed_sec, 1) if elapsed_sec is not None else None,
    }


async def watch_snapshots[K, S](
    key: K,
    first: S,
    poll: Callable[[K], Awaitable[tuple[K, S] | None]],
    *,
    interval: float,
    active: Callable[[S], bool],
) -> AsyncIterator[S | None]:
    """첫 스냅샷 → `interval`마다 `poll(key)`가 바뀐 스냅샷을 주면 낸다. `active`가 False인
    스냅샷을 내면 끝난다. 변화가 없으면 `HEARTBEAT_SECONDS`마다 `None`(연결 유지 신호)."""
    yield first
    if not active(first):
        return
    loop = asyncio.get_running_loop()
    opened = last_sent = loop.time()
    while loop.time() - opened < MAX_STREAM_SECONDS:
        await asyncio.sleep(interval)
        changed = await poll(key)
        if changed is None:
            if loop.time() - last_sent >= HEARTBEAT_SECONDS:
                last_sent = loop.time()
                yield None
            continue
        key, snapshot = changed
        last_sent = loop.time()
        yield snapshot
        if not active(snapshot):
            return
