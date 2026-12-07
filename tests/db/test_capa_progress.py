"""CAPA 작성 진행 구독 — 실제 PostgreSQL 18.

진행 SSE는 DB에 저장된 실행 기록(`capa_agent_run`)만 보낸다. 그래서 그래프를 돌리지 않고
기록을 직접 쌓아(분석 쪽이 하는 일을 흉내) 스냅샷이 기록을 따라가는지 확인한다:
작성 중 → 안별 상태 변화 → 끝, 겹친 실행, 다시 연결, 멈춘 실행 정리, HTTP 계약.
"""

import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text, update

from app.core.config import get_settings
from app.core.exceptions import CapaNotFoundError
from app.db import Database
from app.models import CapaAgentRun, People
from app.repositories.batch_analysis_repository import BatchAnalysisRepository
from app.repositories.capa_agent_repository import CapaAgentRepository
from app.repositories.rca_repository import RcaRepository
from app.schemas.capa_review import CapaProgressResponse
from app.services.agent_service import AgentService
from app.services.capa_agent_service import CapaAgentService, capa_runs, fold_progress
from app.services.investigation_context_service import InvestigationContextService
from tests.db.accounts import password_hash
from tests.db.test_capa import INCIDENT, REVIEWER, prepare
from tests.db.test_capa_api import (  # noqa: F401  (autouse 대본 그래프, 로그인 도우미)
    BASE,
    scripted_graph,
    sign_in,
)

pytestmark = pytest.mark.anyio


def step(event: str, cause_no: int, action_type: str, stage: str, **extra: Any) -> dict[str, Any]:
    return {
        "stage": 1,
        "text": f"R{cause_no} {action_type} {stage}",
        "at": "2026-12-07T00:00:00+00:00",
        "data": {
            "event": event,
            "cause_no": cause_no,
            "action_type": action_type,
            "task_stage": stage,
            **extra,
        },
    }


def run_row(run_no: int, status: str, steps: list[dict[str, Any]]) -> CapaAgentRun:
    return CapaAgentRun(
        run_id=uuid4(),
        rca_id=1,
        run_no=run_no,
        status=status,
        steps=steps,
        started_at=datetime(2026, 12, 7, 9, 0),
        finished_at=None if status == "running" else datetime(2026, 12, 7, 9, 1),
    )


def states(progress: CapaProgressResponse) -> dict[tuple[int, str, str], str]:
    return {(t.cause_no, t.code, t.stage): t.state for t in progress.tasks}


# ── 접기 (순수 함수) ─────────────────────────────────────────────────────────


def test_fold_turns_step_events_into_task_states() -> None:
    running = run_row(
        1,
        "running",
        [
            step("start", 1, "시정조치", "초안"),
            step("start", 1, "예방조치", "초안"),
            step("done", 1, "예방조치", "초안", ok=True),
            step("start", 2, "시정조치", "초안"),
            step("done", 2, "시정조치", "초안", ok=False),
            {"stage": 0, "text": "무시", "at": "x", "data": {}},
        ],
    )
    progress = fold_progress(1, 1, running, [running], latest_elapsed_sec=3.0)
    assert progress.writing and progress.running_runs == 1 and progress.run.elapsed_sec == 3.0
    assert states(progress) == {
        (1, "CA", "초안"): "writing",
        (1, "PA", "초안"): "written",  # 작성은 끝났지만 저장 전
        (2, "CA", "초안"): "failed",
    }
    assert [t.cause_label for t in progress.tasks] == ["R1", "R1", "R2"]  # 원인·조치 순


def test_fold_lets_later_runs_win_and_ignores_older_finished_runs() -> None:
    old = [step("start", 9, "시정조치", "초안")]  # 끝난 옛 실행: 최근도 실행 중도 아니라 안 본다
    running_a = run_row(
        2, "running", [step("start", 1, "시정조치", "초안"), step("failed", 1, "시정조치", "초안")]
    )
    running_b = run_row(3, "running", [step("start", 1, "시정조치", "초안")])  # 다시 쓰는 중
    finished = run_row(1, "done", old)
    progress = fold_progress(1, 1, running_b, [running_a, running_b], latest_elapsed_sec=0.0)
    assert progress.running_runs == 2
    assert states(progress) == {(1, "CA", "초안"): "writing"}  # 나중 실행의 기록이 이긴다
    assert finished.run_no == 1


@pytest.mark.parametrize("status", ["cancelled", "failed"])
def test_fold_does_not_leave_tasks_writing_after_the_run_ended(status: str) -> None:
    ended = run_row(
        1,
        status,
        [
            step("start", 1, "시정조치", "초안"),
            step("start", 1, "예방조치", "초안"),
            step("done", 1, "예방조치", "초안", ok=True),
            {"stage": 0, "text": "작성이 취소됨", "at": "x", "data": {"event": status}},
        ],
    )
    progress = fold_progress(1, 1, ended, [], latest_elapsed_sec=1.0)
    assert not progress.writing
    # 작성만 끝나고 저장되지 않은 안도 실패다
    assert states(progress) == {(1, "CA", "초안"): "failed", (1, "PA", "초안"): "failed"}


def test_fold_marks_only_saved_tasks_done() -> None:
    finished = run_row(
        1,
        "done",
        [
            step("start", 1, "시정조치", "초안"),
            step("done", 1, "시정조치", "초안", ok=True),
            step("start", 1, "예방조치", "초안"),
            step("done", 1, "예방조치", "초안", ok=True),
            step("done", 1, "시정조치", "초안", ok=True, saved=True),
            step("failed", 1, "예방조치", "초안"),  # 저장할 차례가 아니어서 버림
        ],
    )
    progress = fold_progress(1, 1, finished, [], latest_elapsed_sec=1.0)
    assert states(progress) == {(1, "CA", "초안"): "done", (1, "PA", "초안"): "failed"}


def test_fold_without_a_run_is_not_found() -> None:
    with pytest.raises(CapaNotFoundError):
        fold_progress(1, 1, None, [], latest_elapsed_sec=0.0)


# ── 구독 (DB 기록을 따라간다) ────────────────────────────────────────────────


def make_service(database: Database, timeout: int = 600) -> CapaAgentService:
    settings = get_settings().model_copy(
        update={"CAPA_PROGRESS_POLL_SECONDS": 0.05, "CAPA_RUN_TIMEOUT_SECONDS": timeout}
    )
    return CapaAgentService(
        database,
        AgentService(None, settings),  # type: ignore[arg-type]  # 진행 읽기에는 쓰지 않는다
        settings,
        repository_factory=CapaAgentRepository,
        rca_repository_factory=RcaRepository,
        context_service_factory=lambda s: InvestigationContextService(BatchAnalysisRepository(s)),
    )


async def start_run(database: Database, rca_id: int) -> UUID:
    async with database.transaction() as session:
        run = await CapaAgentRepository(session).insert_run(rca_id, uuid4())
        return run.run_id


async def record(
    database: Database, run_id: UUID, *steps: dict[str, Any], finish: str | None = None
):
    async with database.transaction() as session:
        repo = CapaAgentRepository(session)
        if finish is None:
            for s in steps:
                await repo.append_step(run_id, s)
        else:
            await repo.finish_run(run_id, finish, steps)


async def take(stream: AsyncIterator[CapaProgressResponse | None]) -> CapaProgressResponse | None:
    with anyio.fail_after(5):
        return await anext(stream)


async def test_snapshots_follow_the_stored_progress_and_end_when_nothing_is_writing(
    database: Database,
) -> None:
    rca_id = await prepare(database)
    service = make_service(database)
    run_id = await start_run(database, rca_id)

    stream = await service.watch_progress(INCIDENT)
    first = await take(stream)
    assert first is not None and first.writing and first.tasks == []

    await record(database, run_id, step("start", 1, "시정조치", "초안"))
    second = await take(stream)
    assert second is not None and states(second) == {(1, "CA", "초안"): "writing"}

    await record(database, run_id, step("done", 1, "시정조치", "초안", ok=True))
    written = await take(stream)
    assert written is not None and states(written) == {(1, "CA", "초안"): "written"}

    await record(
        database,
        run_id,
        step("done", 1, "시정조치", "초안", ok=True, saved=True),
        finish="done",
    )
    last = await take(stream)
    assert last is not None and not last.writing
    assert states(last) == {(1, "CA", "초안"): "done"}
    assert last.run.status == "done" and last.run.duration_sec is not None
    with pytest.raises(StopAsyncIteration):
        await take(stream)

    # 끝난 뒤 다시 연결하면 같은 최종 스냅샷 하나로 끝난다 (실시간으로 본 것과 같다)
    again = await service.watch_progress(INCIDENT)
    replay = await take(again)
    assert replay is not None and states(replay) == states(last) and not replay.writing
    with pytest.raises(StopAsyncIteration):
        await take(again)


async def test_overlapping_runs_keep_the_stream_open_until_all_finish(database: Database) -> None:
    rca_id = await prepare(database)
    service = make_service(database)
    first_run = await start_run(database, rca_id)
    second_run = await start_run(database, rca_id)

    stream = await service.watch_progress(INCIDENT)
    snapshot = await take(stream)
    assert snapshot is not None and snapshot.running_runs == 2

    await record(database, first_run, step("start", 1, "시정조치", "평가 계획"), finish="done")
    snapshot = await take(stream)
    assert snapshot is not None and snapshot.writing and snapshot.running_runs == 1

    await record(database, second_run, step("start", 2, "예방조치", "초안"), finish="done")
    snapshot = await take(stream)
    assert snapshot is not None and not snapshot.writing
    with pytest.raises(StopAsyncIteration):
        await take(stream)


async def test_a_stale_run_is_closed_when_progress_is_read(database: Database) -> None:
    rca_id = await prepare(database)
    await start_run(database, rca_id)
    async with database.transaction() as session:
        await session.execute(
            text("UPDATE capa_agent_run SET started_at = LOCALTIMESTAMP - interval '2 hours'")
        )
    progress = await make_service(database).get_progress(INCIDENT)
    assert not progress.writing and progress.run.status == "failed"


async def test_progress_needs_a_run(database: Database) -> None:
    await prepare(database)
    service = make_service(database)
    with pytest.raises(CapaNotFoundError, match="CAPA run"):
        await service.watch_progress(INCIDENT)
    with pytest.raises(CapaNotFoundError):
        await service.get_progress(INCIDENT)


# ── HTTP ─────────────────────────────────────────────────────────────────────


@pytest.fixture
async def rca_id(database: Database) -> int:
    rca_id = await prepare(database)
    async with database.transaction() as session:
        await session.execute(
            update(People)
            .where(People.person_id == REVIEWER)
            .values(login_id="reviewer", pwd_hash=password_hash(), role="품질 담당자")
        )
    return rca_id


async def test_progress_endpoints_need_a_login_and_a_run(client: AsyncClient, rca_id: int) -> None:
    assert (await client.get(f"{BASE}/progress")).status_code == 401
    assert (await client.get(f"{BASE}/events")).status_code == 401
    await sign_in(client)
    assert (await client.get(f"{BASE}/progress")).status_code == 404
    assert (await client.get(f"{BASE}/events")).status_code == 404  # 스트림이 열리기 전에
    assert (await client.get("/api/v1/capa/999/agent/progress")).status_code == 404


async def test_progress_and_events_after_a_real_run(client: AsyncClient, rca_id: int) -> None:
    await sign_in(client)
    assert (await client.post(BASE)).status_code == 202
    await capa_runs.wait(rca_id)

    body = (await client.get(f"{BASE}/progress")).json()
    assert body["writing"] is False and body["run"]["status"] == "done"
    assert [(t["cause_label"], t["code"], t["stage"], t["state"]) for t in body["tasks"]] == [
        ("R1", "CA", "초안", "done"), ("R1", "PA", "초안", "done"),
        ("R2", "CA", "초안", "done"), ("R2", "PA", "초안", "done"),
    ]  # fmt: skip

    events = await client.get(f"{BASE}/events")  # 끝난 실행이라 스냅샷 1건 + [DONE]
    assert events.status_code == 200
    assert events.headers["content-type"].startswith("text/event-stream")
    assert events.headers["cache-control"] == "no-cache"
    lines = [line for line in events.text.splitlines() if line]
    assert lines[0] == "retry: 3000" and lines[-1] == "data: [DONE]"
    event = json.loads(lines[1].removeprefix("data: "))
    assert event["type"] == "progress" and event["content"] == body  # 폴링과 같은 스냅샷
