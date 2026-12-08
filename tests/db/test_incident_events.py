"""보고서 관리 목록 변경 구독(SSE) — 실제 PostgreSQL 18 (testcontainers).

httpx `ASGITransport`는 끝나지 않는 스트림을 나눠 읽지 못하므로 `service.watch`를 직접 소비한다.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing

import pytest
from sqlalchemy import delete, update

from app.api.v1.incidents import stream_incidents
from app.core.config import get_settings
from app.db import Database
from app.models import IncidentReport, RcaAgentRun
from app.schemas.auth import UserProfile
from app.schemas.incident import IncidentListEvent
from app.services import report_workflow as wf
from app.services.capa_service import CapaService
from app.services.incident_watch_service import IncidentWatchService
from tests.db import report_seed as seed

pytestmark = pytest.mark.anyio

POLL = 0.05


def _service(db: Database) -> IncidentWatchService:
    return IncidentWatchService(
        db, get_settings().model_copy(update={"INCIDENT_POLL_SECONDS": POLL})
    )


async def _next(stream: AsyncIterator[IncidentListEvent | None]) -> IncidentListEvent:
    async def read() -> IncidentListEvent:
        async for event in stream:
            if event is not None:
                return event
        raise AssertionError("스트림이 끝남")

    return await asyncio.wait_for(read(), timeout=5)


async def _set(db: Database, **values: object) -> None:
    async with db.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == seed.INCIDENT)
            .values(**values)
        )


async def test_every_list_change_sends_an_event(database: Database) -> None:
    await seed.prepare_incident(database)
    run_id = uuid.uuid4()
    async with database.transaction() as session:
        session.add(
            RcaAgentRun(run_id=run_id, incident_id=seed.INCIDENT, run_no=1, status="running")
        )

    async with aclosing(await _service(database).watch(seed.ENGINEER)) as stream:
        assert (await _next(stream)).type == "incidents"  # 연결 직후, 아무것도 안 바뀌어도

        await _set(database, status=wf.RCA_RUNNING)
        await _next(stream)

        # RCA 실패: 사건 행은 그대로고 실행 상태만 바뀐다
        async with database.transaction() as session:
            await session.execute(
                update(RcaAgentRun).where(RcaAgentRun.run_id == run_id).values(status="failed")
            )
        await _next(stream)

        await seed.add_rca(database)
        await _next(stream)
        await seed.add_capa(database)  # CAPA 초안: 사건 행은 그대로
        await _next(stream)

        await seed.add_incident(database, 2, 7, incident_no="INC-2021-0121-850")
        await _next(stream)
        async with database.transaction() as session:
            await session.execute(delete(IncidentReport).where(IncidentReport.incident_id == 2))
        await _next(stream)


async def test_capa_report_approval_sends_an_event(database: Database) -> None:
    """CAPA 보고서 승인은 사건 상태를 바꾸지 않지만 최근 갱신 일시가 바뀌어 목록이 갱신된다."""
    await seed.prepare_incident(database, status=wf.COMPLETION_WRITING)
    await seed.add_rca(database)
    await seed.add_capa(database)
    qa = UserProfile(person_id=seed.QA, login_id="qa", person_name=None, role=wf.ROLE_QA)
    async with aclosing(await _service(database).watch(seed.ENGINEER)) as stream:
        await _next(stream)
        await CapaService(database).approve_report(seed.INCIDENT, qa)
        await _next(stream)


async def test_no_event_without_change_or_for_others(database: Database) -> None:
    await seed.prepare_incident(database)
    service = _service(database)
    async with (
        aclosing(await service.watch(seed.QA)) as mine,
        aclosing(await service.watch(seed.OTHER_QA)) as other,
    ):
        await _next(mine)
        await _next(other)
        waiting = asyncio.ensure_future(anext(other))
        await asyncio.sleep(POLL * 4)
        assert not waiting.done()  # 변화 없음

        await _set(database, status=wf.RCA_REVIEW)
        await _next(mine)
        await asyncio.sleep(POLL * 4)
        assert not waiting.done()  # 남의 사건

        # 담당자가 바뀌면 새 담당자와 이전 담당자 둘 다
        await _set(database, qa_id=seed.OTHER_QA)
        await _next(mine)
        assert await asyncio.wait_for(waiting, timeout=5) is not None


async def test_reconnect_sends_an_event_again(database: Database) -> None:
    await seed.prepare_incident(database)
    service = _service(database)
    async with aclosing(await service.watch(seed.ENGINEER)) as stream:
        await _next(stream)
    await _set(database, status=wf.RCA_RUNNING)  # 끊긴 동안 바뀜
    async with aclosing(await service.watch(seed.ENGINEER)) as stream:
        await _next(stream)


async def test_change_between_connect_and_first_event_is_not_lost(database: Database) -> None:
    await seed.prepare_incident(database)
    stream = await _service(database).watch(seed.ENGINEER)
    async with aclosing(stream):
        await _set(database, status=wf.RCA_RUNNING)  # 기준을 읽은 뒤, 첫 이벤트 전
        await _next(stream)
        await _next(stream)


async def test_sse_format(database: Database) -> None:
    await seed.prepare_incident(database)
    response = await stream_incidents(seed.ENGINEER, _service(database))
    assert response.media_type == "text/event-stream"
    lines = response.body_iterator
    try:
        assert await anext(lines) == "retry: 3000\n\n"
        assert await anext(lines) == 'event: incidents\ndata: {"type":"incidents"}\n\n'
    finally:
        await lines.aclose()
