"""CAPA 실행 기록·검토 이력·확정 조치의 저장과 조회 (capa_agent_run, capa_action_revision,
capa_plan, capa_action).

비즈니스 판단(시작 가능 상태, 승인 순서, 버전 확인 등)은 서비스가 한다. commit은 하지 않는다.
발생보고서 잠금과 RCA 보고서·근본원인 조회는 `RcaRepository`가 한다.
"""

import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import date
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CapaAction,
    CapaActionRevision,
    CapaAgentRun,
    CapaPlan,
    People,
)

STALE_TEXT = "작성이 시간 안에 끝나지 않아 멈춤"

# 진행 단계 배열(:steps)의 원소마다 DB 시계(started_at·finished_at과 같은 기준)의 `at`을 단다.
_STEPS_ARRAY = (
    "coalesce((SELECT jsonb_agg(jsonb_set(t.e, '{at}', "
    "to_jsonb(to_char(LOCALTIMESTAMP, 'YYYY-MM-DD\"T\"HH24:MI:SS.US')))) "
    "FROM jsonb_array_elements(CAST(:steps AS jsonb)) AS t(e)), CAST('[]' AS jsonb))"
)


def _steps_json(steps: Iterable[dict[str, Any]]) -> str:
    return json.dumps([{"data": {}, **s} for s in steps], ensure_ascii=False, default=str)


class CapaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── 실행 기록 ────────────────────────────────────────────────────────────

    async def expire_stale_runs(self, rca_id: int, timeout_seconds: int) -> int:
        """시간 안에 끝나지 않은 running 실행을 failed로 (워커가 죽어 남은 기록)."""
        step = {"stage": 0, "text": STALE_TEXT, "data": {"event": "failed"}}
        result = await self._session.execute(
            text(
                "UPDATE capa_agent_run "
                "SET status = 'failed', finished_at = LOCALTIMESTAMP, "
                f"steps = steps || {_STEPS_ARRAY} "
                "WHERE rca_id = :rca_id AND status = 'running' "
                "AND started_at < LOCALTIMESTAMP - make_interval(secs => :timeout)"
            ),
            {
                "steps": _steps_json([step]),
                "rca_id": rca_id,
                "timeout": timeout_seconds,
            },
        )
        return result.rowcount or 0

    async def get_running_run(self, rca_id: int) -> CapaAgentRun | None:
        stmt = (
            select(CapaAgentRun)
            .where(CapaAgentRun.rca_id == rca_id, CapaAgentRun.status == "running")
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def list_running_runs(self, rca_id: int) -> list[CapaAgentRun]:
        stmt = (
            select(CapaAgentRun)
            .where(CapaAgentRun.rca_id == rca_id, CapaAgentRun.status == "running")
            .order_by(CapaAgentRun.run_no)
        )
        return list(await self._session.scalars(stmt))

    async def progress_marker(self, rca_id: int) -> dict[str, Any] | None:
        """모든 실행의 가벼운 표식 (진행 SSE가 바뀌었는지 볼 때). 시간은 DB 시계 기준 초.

        statuses = 실행 순서대로의 상태 목록, n_steps = 모든 실행의 진행 기록 수의 합.
        """
        result = await self._session.execute(
            text(
                "SELECT count(*)::int AS n_runs, "
                "string_agg(status, ',' ORDER BY run_no) AS statuses, "
                "coalesce(sum(jsonb_array_length(steps)), 0)::int AS n_steps, "
                "coalesce(max(EXTRACT(EPOCH FROM LOCALTIMESTAMP - started_at)) "
                "FILTER (WHERE status = 'running'), 0) AS running_sec, "
                "(SELECT EXTRACT(EPOCH FROM coalesce(finished_at, LOCALTIMESTAMP) - started_at) "
                " FROM capa_agent_run WHERE rca_id = :rca_id "
                " ORDER BY run_no DESC LIMIT 1) AS latest_elapsed_sec "
                "FROM capa_agent_run WHERE rca_id = :rca_id"
            ),
            {"rca_id": rca_id},
        )
        row = result.mappings().one()
        if row["n_runs"] == 0:
            return None
        return {
            **row,
            "running_sec": max(0.0, float(row["running_sec"])),
            "latest_elapsed_sec": max(0.0, float(row["latest_elapsed_sec"])),
        }

    async def get_latest_run(self, rca_id: int) -> CapaAgentRun | None:
        stmt = (
            select(CapaAgentRun)
            .where(CapaAgentRun.rca_id == rca_id)
            .order_by(CapaAgentRun.run_no.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def insert_run(self, rca_id: int, run_id: uuid.UUID) -> CapaAgentRun:
        next_no = select(func.coalesce(func.max(CapaAgentRun.run_no), 0) + 1).where(
            CapaAgentRun.rca_id == rca_id
        )
        run_no = await self._session.scalar(next_no)
        run = CapaAgentRun(run_id=run_id, rca_id=rca_id, run_no=run_no, status="running")
        self._session.add(run)
        await self._session.flush()
        await self._session.refresh(run)
        return run

    async def append_step(self, run_id: uuid.UUID, step: dict[str, Any]) -> None:
        await self._session.execute(
            text(
                f"UPDATE capa_agent_run SET steps = steps || {_STEPS_ARRAY} WHERE run_id = :run_id"
            ),
            {"steps": _steps_json([step]), "run_id": run_id},
        )

    async def lock_running_run(self, run_id: uuid.UUID) -> bool:
        """아직 running인 실행을 잠근다. 만료·취소로 이미 끝난 실행이면 False."""
        stmt = (
            select(CapaAgentRun.run_id)
            .where(CapaAgentRun.run_id == run_id, CapaAgentRun.status == "running")
            .with_for_update()
        )
        return await self._session.scalar(stmt) is not None

    async def finish_run(
        self, run_id: uuid.UUID, status: str, steps: Iterable[dict[str, Any]] = ()
    ) -> bool:
        """running인 실행만 끝낸다. 이미 끝난 실행(만료 등)의 상태는 바꾸지 않고 False."""
        # 상태와 단계를 한 문장으로 쓴다 — 단계 기록이 따로 실패해 결과 저장을 되돌리지 않게.
        result = await self._session.execute(
            text(
                "UPDATE capa_agent_run SET status = :status, finished_at = LOCALTIMESTAMP, "
                f"steps = steps || {_STEPS_ARRAY} "
                "WHERE run_id = :run_id AND status = 'running'"
            ),
            {"status": status, "steps": _steps_json(steps), "run_id": run_id},
        )
        return result.rowcount > 0

    # ── 검토 이력 ────────────────────────────────────────────────────────────

    async def list_revisions(self, rca_id: int) -> list[CapaActionRevision]:
        """조치·단계별로 묶어 이벤트 순서(seq)대로."""
        stmt = (
            select(CapaActionRevision)
            .where(CapaActionRevision.rca_id == rca_id)
            .order_by(
                CapaActionRevision.cause_no,
                CapaActionRevision.action_type,
                CapaActionRevision.stage,
                CapaActionRevision.seq,
            )
        )
        return list(await self._session.scalars(stmt))

    async def insert_revision(
        self,
        *,
        rca_id: int,
        cause_no: int,
        action_type: str,
        stage: str,
        status: str,
        revision: int,
        reason: str | None = None,
        fields: dict[str, str | None] | None = None,
        evidence: Sequence[dict[str, Any]] = (),
        run_id: uuid.UUID | None = None,
        reviewer_id: int | None = None,
    ) -> CapaActionRevision:
        """이벤트 한 건. seq는 같은 조치·단계의 마지막 seq + 1. PK 충돌 = 다른 요청이 먼저 저장."""
        next_seq = select(func.coalesce(func.max(CapaActionRevision.seq), 0) + 1).where(
            CapaActionRevision.rca_id == rca_id,
            CapaActionRevision.cause_no == cause_no,
            CapaActionRevision.action_type == action_type,
            CapaActionRevision.stage == stage,
        )
        row = CapaActionRevision(
            rca_id=rca_id,
            cause_no=cause_no,
            action_type=action_type,
            stage=stage,
            seq=await self._session.scalar(next_seq),
            revision=revision,
            status=status,
            reason=reason,
            evidence=list(evidence),
            run_id=run_id,
            reviewer_id=reviewer_id,
            **(fields or {}),
        )
        self._session.add(row)
        await self._session.flush()
        await self._session.refresh(row)
        return row

    # ── 확정 ─────────────────────────────────────────────────────────────────

    async def get_plan(self, rca_id: int) -> CapaPlan | None:
        return await self._session.scalar(select(CapaPlan).where(CapaPlan.rca_id == rca_id))

    async def insert_plan(
        self,
        *,
        rca_id: int,
        capa_no: str,
        plan_version: str,
        written_date: date,
        owner_id: int,
    ) -> CapaPlan:
        plan = CapaPlan(
            rca_id=rca_id,
            capa_no=capa_no,
            plan_version=plan_version,
            written_date=written_date,
            owner_id=owner_id,
        )
        self._session.add(plan)
        await self._session.flush()
        await self._session.refresh(plan)
        return plan

    async def insert_actions(self, rows: Iterable[dict[str, Any]]) -> list[CapaAction]:
        actions = [CapaAction(**row) for row in rows]
        self._session.add_all(actions)
        await self._session.flush()
        return actions

    async def list_actions(self, rca_id: int) -> list[CapaAction]:
        stmt = (
            select(CapaAction)
            .where(CapaAction.rca_id == rca_id)
            .order_by(CapaAction.cause_no, CapaAction.action_type)
        )
        return list(await self._session.scalars(stmt))

    async def existing_person_ids(self, person_ids: Iterable[int]) -> set[int]:
        ids = set(person_ids)
        if not ids:
            return set()
        stmt = select(People.person_id).where(People.person_id.in_(ids))
        return set(await self._session.scalars(stmt))
