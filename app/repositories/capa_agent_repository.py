"""CAPA 실행 기록·검토 이력·확정 조치·유효성 평가의 저장과 조회 (capa_agent_run,
capa_action_revision, capa_plan, capa_action, capa_eval_batch).

비즈니스 판단(시작 가능 상태, 승인 순서, 버전 확인 등)은 서비스가 한다. commit은 하지 않는다.
발생보고서 잠금과 RCA 보고서·근본원인 조회는 `RcaRepository`가 한다.
"""

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import func, insert, select, text, update

from app.models import (
    CapaAction,
    CapaActionRevision,
    CapaAgentRun,
    CapaEvalBatch,
    CapaPlan,
)
from app.repositories.agent_run import LAST_ACTIVITY, AgentRunRepository
from app.repositories.capa_repository import CapaRepository


class CapaAgentRepository(AgentRunRepository, CapaRepository):
    """CAPA Agent용 저장소. 계획·조치·보고서 단위 평가 조회·저장은 보고서 화면의
    `CapaRepository`를 그대로 쓴다 (`get_plan(incident_id)`, `list_actions`, `upsert_review`)."""

    model = CapaAgentRun
    table = "capa_agent_run"
    owner = "rca_id"
    stale_text = "작성이 시간 안에 끝나지 않아 멈춤"
    stale_since = LAST_ACTIVITY  # 원인이 많으면 오래 걸리므로 마지막 진행 기록 기준

    # ── 실행 기록 ────────────────────────────────────────────────────────────

    async def list_running_runs(self, rca_id: int) -> list[CapaAgentRun]:
        stmt = (
            select(CapaAgentRun)
            .where(CapaAgentRun.rca_id == rca_id, CapaAgentRun.status == "running")
            .order_by(CapaAgentRun.run_no)
        )
        return list(await self._session.scalars(stmt))

    async def progress_marker(self, rca_id: int) -> dict[str, Any] | None:
        """모든 실행의 가벼운 표식 (진행 SSE가 바뀌었는지 볼 때). 시간은 DB 시계 기준 초.

        statuses = 실행 순서대로의 상태 목록, n_steps = 모든 실행의 진행 기록 수의 합,
        idle_sec = running 실행 중 진행 기록이 가장 오래 없는 시간.
        """
        result = await self._session.execute(
            text(
                "SELECT count(*)::int AS n_runs, "
                "string_agg(status, ',' ORDER BY run_no) AS statuses, "
                "coalesce(sum(jsonb_array_length(steps)), 0)::int AS n_steps, "
                f"coalesce(max(EXTRACT(EPOCH FROM CURRENT_TIMESTAMP - {LAST_ACTIVITY})) "
                "FILTER (WHERE status = 'running'), 0) AS idle_sec, "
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
            "idle_sec": max(0.0, float(row["idle_sec"])),
            "latest_elapsed_sec": max(0.0, float(row["latest_elapsed_sec"])),
        }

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

    async def list_ready_for_evaluation(self, status: str) -> list[int]:
        """`status`(CAPA 진행 중)이고 조치가 1건 이상·모두 완료인데 유효성 평가 이력이 없고
        마지막 실행이 실패하지 않은 사건 ID."""
        rows = await self._session.execute(
            text(
                """
                SELECT i.incident_id
                FROM incident_report i
                JOIN rca_report r ON r.incident_id = i.incident_id
                JOIN capa_action a ON a.rca_id = r.rca_id
                WHERE i.status = :status
                  AND NOT EXISTS (
                      SELECT 1 FROM capa_action_revision v
                      WHERE v.rca_id = r.rca_id AND v.stage = :eval_stage)
                  AND coalesce((
                      SELECT g.status FROM capa_agent_run g
                      WHERE g.rca_id = r.rca_id ORDER BY g.run_no DESC LIMIT 1), '') <> 'failed'
                GROUP BY i.incident_id
                HAVING bool_and(a.status = :done)
                ORDER BY i.incident_id
                """
            ),
            {"status": status, "eval_stage": "유효성 평가", "done": "완료"},
        )
        return list(rows.scalars())

    # ── 확정 ─────────────────────────────────────────────────────────────────

    async def insert_plan(
        self,
        *,
        rca_id: int,
        capa_no: str,
        plan_version: str,
        owner_id: int,
    ) -> CapaPlan:
        plan = CapaPlan(
            rca_id=rca_id,
            capa_no=capa_no,
            plan_version=plan_version,
            written_date=func.current_date(),  # 다른 CAPA 시각과 같은 DB 시계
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

    async def save_evaluation(
        self,
        *,
        rca_id: int,
        cause_no: int,
        action_type: str,
        eval_result: str,
        effectiveness: str,
        judgment_basis: str,
        batches: Iterable[tuple[int, int]],
    ) -> None:
        """승인된 유효성 평가를 확정 조치에 쓴다: 평가 결과 칸 + 평가에 쓴 배치
        (step_no, order_id)."""
        await self._session.execute(
            update(CapaAction)
            .where(
                CapaAction.rca_id == rca_id,
                CapaAction.cause_no == cause_no,
                CapaAction.action_type == action_type,
            )
            .values(
                eval_result=eval_result,
                effectiveness=effectiveness,
                judgment_basis=judgment_basis,
                evaluated_at=func.localtimestamp(),
            )
        )
        rows = [
            {
                "rca_id": rca_id,
                "cause_no": cause_no,
                "action_type": action_type,
                "step_no": step_no,
                "order_id": order_id,
            }
            for step_no, order_id in batches
        ]
        if rows:
            await self._session.execute(insert(CapaEvalBatch), rows)
