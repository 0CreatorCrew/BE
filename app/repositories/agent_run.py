"""에이전트 실행 기록(rca_agent_run·capa_agent_run) 공용 쿼리.

두 테이블은 소유 키(incident_id / rca_id)만 다르고 모양이 같다. 진행 단계 시각(`at`)은 DB 시계를
UTC로 바꿔 `Z`를 붙인다 (API로 나가므로 브라우저가 시간대를 알 수 있게). 멈춘 실행을 판단하는
기준 시각(`stale_since`)은 하위 클래스가 정하고, 비교는 timestamptz로 한다
(tz 없는 started_at은 DB 세션 시간대로 해석).
"""

import json
import uuid
from collections.abc import Iterable
from typing import Any, ClassVar

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

# 진행 단계 배열(:steps)의 원소마다 DB 시계(UTC, `Z`)의 `at`을 단다.
STEPS_ARRAY = (
    "coalesce((SELECT jsonb_agg(jsonb_set(t.e, '{at}', "
    "to_jsonb(to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', "
    '\'YYYY-MM-DD"T"HH24:MI:SS.US"Z"\')))) '
    "FROM jsonb_array_elements(CAST(:steps AS jsonb)) AS t(e)), CAST('[]' AS jsonb))"
)
STARTED = "CAST(started_at AS timestamptz)"
# 실행이 마지막으로 진행 기록을 남긴 시각 (없으면 시작 시각).
LAST_ACTIVITY = (
    "coalesce(CAST(steps -> -1 ->> 'at' AS timestamptz), CAST(started_at AS timestamptz))"
)


def steps_json(steps: Iterable[dict[str, Any]]) -> str:
    return json.dumps([{"data": {}, **s} for s in steps], ensure_ascii=False, default=str)


class AgentRunRepository:
    """실행 기록 공용 쿼리. 하위 클래스가 모델·테이블·소유 키·만료 기준·만료 문구를 정한다."""

    model: ClassVar[type]
    table: ClassVar[str]
    owner: ClassVar[str]
    stale_text: ClassVar[str]
    stale_since: ClassVar[str]
    """이 시각에서 timeout이 지나면 멈춘 실행으로 본다 (`STARTED` 또는 `LAST_ACTIVITY`)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _owner_col(self):
        return getattr(self.model, self.owner)

    async def expire_stale_runs(self, owner_id: int, timeout_seconds: int) -> int:
        """`stale_since`에서 timeout이 지난 running 실행을 failed로 (워커가 죽어 남은 기록)."""
        step = {"stage": 0, "text": self.stale_text, "data": {"event": "failed"}}
        result = await self._session.execute(
            text(
                f"UPDATE {self.table} "
                "SET status = 'failed', finished_at = LOCALTIMESTAMP, "
                f"steps = steps || {STEPS_ARRAY} "
                f"WHERE {self.owner} = :owner_id AND status = 'running' "
                f"AND {self.stale_since} < CURRENT_TIMESTAMP - make_interval(secs => :timeout)"
            ),
            {"steps": steps_json([step]), "owner_id": owner_id, "timeout": timeout_seconds},
        )
        return result.rowcount or 0

    async def get_running_run(self, owner_id: int):
        stmt = (
            select(self.model)
            .where(self._owner_col() == owner_id, self.model.status == "running")
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def get_latest_run(self, owner_id: int):
        stmt = (
            select(self.model)
            .where(self._owner_col() == owner_id)
            .order_by(self.model.run_no.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def insert_run(self, owner_id: int, run_id: uuid.UUID):
        next_no = select(func.coalesce(func.max(self.model.run_no), 0) + 1).where(
            self._owner_col() == owner_id
        )
        run_no = await self._session.scalar(next_no)
        run = self.model(run_id=run_id, run_no=run_no, status="running", **{self.owner: owner_id})
        self._session.add(run)
        await self._session.flush()
        await self._session.refresh(run)
        return run

    async def append_step(self, run_id: uuid.UUID, step: dict[str, Any]) -> None:
        await self._session.execute(
            text(f"UPDATE {self.table} SET steps = steps || {STEPS_ARRAY} WHERE run_id = :run_id"),
            {"steps": steps_json([step]), "run_id": run_id},
        )

    async def lock_running_run(self, run_id: uuid.UUID) -> bool:
        """아직 running인 실행을 잠근다. 만료·취소로 이미 끝난 실행이면 False."""
        stmt = (
            select(self.model.run_id)
            .where(self.model.run_id == run_id, self.model.status == "running")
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
                f"UPDATE {self.table} SET status = :status, finished_at = LOCALTIMESTAMP, "
                f"steps = steps || {STEPS_ARRAY} "
                "WHERE run_id = :run_id AND status = 'running'"
            ),
            {"status": status, "steps": steps_json(steps), "run_id": run_id},
        )
        return result.rowcount > 0
