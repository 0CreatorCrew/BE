"""RCA 실행 기록·결과 저장과 조회 (rca_agent_run, rca_report, rca_hypothesis, rca_five_why,
rca_root_cause, rca_data_source).

비즈니스 판단(시작 가능 상태, 조사자 결정 등)은 서비스가 한다. commit은 하지 않는다.
"""

import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    CapaPlan,
    IncidentReport,
    People,
    RcaAgentRun,
    RcaDataSource,
    RcaFiveWhy,
    RcaHypothesis,
    RcaReport,
    RcaReportFieldEdit,
    RcaRootCause,
)
from app.schemas.rca_agent import EvidenceRow, HypothesisOutcome, RootCauseResult

STALE_TEXT = "분석이 시간 안에 끝나지 않아 멈춤"


class RcaRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── 발생보고서 ───────────────────────────────────────────────────────────

    async def lock_incident(self, incident_id: int) -> IncidentReport | None:
        """RCA 시작 판단 동안 같은 발생보고서의 동시 시작을 막는다 (SELECT … FOR UPDATE)."""
        stmt = (
            select(IncidentReport)
            .where(IncidentReport.incident_id == incident_id)
            .with_for_update()
        )
        return await self._session.scalar(stmt)

    async def get_incident(self, incident_id: int) -> IncidentReport | None:
        return await self._session.get(IncidentReport, incident_id)

    async def set_incident_status(self, incident_id: int, status: str) -> None:
        await self._session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == incident_id)
            .values(status=status)
        )

    # ── 실행 기록 ────────────────────────────────────────────────────────────

    async def expire_stale_runs(self, incident_id: int, timeout_seconds: int) -> int:
        """시간 안에 끝나지 않은 running 실행을 failed로 (워커가 죽어 남은 기록)."""
        result = await self._session.execute(
            text(
                "UPDATE rca_agent_run "
                "SET status = 'failed', finished_at = LOCALTIMESTAMP, "
                "steps = steps || CAST(:step AS jsonb) "
                "WHERE incident_id = :incident_id AND status = 'running' "
                "AND started_at < LOCALTIMESTAMP - make_interval(secs => :timeout)"
            ),
            {
                "step": json.dumps([_error_step(STALE_TEXT)], ensure_ascii=False),
                "incident_id": incident_id,
                "timeout": timeout_seconds,
            },
        )
        return result.rowcount or 0

    async def get_run(self, run_id: uuid.UUID) -> RcaAgentRun | None:
        return await self._session.get(RcaAgentRun, run_id)

    async def get_latest_done_run(self, incident_id: int) -> RcaAgentRun | None:
        stmt = (
            select(RcaAgentRun)
            .where(RcaAgentRun.incident_id == incident_id, RcaAgentRun.status == "done")
            .order_by(RcaAgentRun.run_no.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def get_running_run(self, incident_id: int) -> RcaAgentRun | None:
        stmt = select(RcaAgentRun).where(
            RcaAgentRun.incident_id == incident_id, RcaAgentRun.status == "running"
        )
        return await self._session.scalar(stmt)

    async def progress_marker(self, incident_id: int) -> dict[str, Any] | None:
        """최신 실행의 가벼운 표식 (SSE가 바뀌었는지 볼 때). 경과 초는 DB 시계 기준."""
        result = await self._session.execute(
            text(
                "SELECT run_id, run_no, status, jsonb_array_length(steps) AS n_steps, "
                "EXTRACT(EPOCH FROM coalesce(finished_at, LOCALTIMESTAMP) - started_at) "
                "AS elapsed_sec "
                "FROM rca_agent_run WHERE incident_id = :incident_id "
                "ORDER BY run_no DESC LIMIT 1"
            ),
            {"incident_id": incident_id},
        )
        row = result.mappings().first()
        if row is None:
            return None
        return {**row, "elapsed_sec": max(0.0, float(row["elapsed_sec"]))}

    async def get_latest_run(self, incident_id: int) -> RcaAgentRun | None:
        stmt = (
            select(RcaAgentRun)
            .where(RcaAgentRun.incident_id == incident_id)
            .order_by(RcaAgentRun.run_no.desc())
            .limit(1)
        )
        return await self._session.scalar(stmt)

    async def insert_run(self, incident_id: int, run_id: uuid.UUID) -> RcaAgentRun:
        next_no = select(func.coalesce(func.max(RcaAgentRun.run_no), 0) + 1).where(
            RcaAgentRun.incident_id == incident_id
        )
        run_no = await self._session.scalar(next_no)
        run = RcaAgentRun(run_id=run_id, incident_id=incident_id, run_no=run_no, status="running")
        self._session.add(run)
        await self._session.flush()
        await self._session.refresh(run)
        return run

    async def append_step(self, run_id: uuid.UUID, step: dict[str, Any]) -> None:
        await self._session.execute(
            text(
                "UPDATE rca_agent_run SET steps = steps || CAST(:step AS jsonb) "
                "WHERE run_id = :run_id"
            ),
            {"step": json.dumps([step], ensure_ascii=False, default=str), "run_id": run_id},
        )

    async def finish_run(
        self, run_id: uuid.UUID, status: str, step: dict[str, Any] | None = None
    ) -> None:
        if step is not None:
            await self.append_step(run_id, step)
        await self._session.execute(
            update(RcaAgentRun)
            .where(RcaAgentRun.run_id == run_id)
            .values(status=status, finished_at=func.localtimestamp())
        )

    # ── 보고서·분석 결과 ─────────────────────────────────────────────────────

    async def get_report(self, incident_id: int) -> RcaReport | None:
        return await self._session.scalar(
            select(RcaReport).where(RcaReport.incident_id == incident_id)
        )

    async def has_capa_plan(self, rca_id: int) -> bool:
        stmt = select(func.count()).select_from(CapaPlan).where(CapaPlan.rca_id == rca_id)
        return bool(await self._session.scalar(stmt))

    async def edited_field_keys(self, rca_id: int) -> set[str]:
        stmt = select(RcaReportFieldEdit.field_key).where(RcaReportFieldEdit.rca_id == rca_id)
        return set(await self._session.scalars(stmt))

    async def list_field_edits(self, rca_id: int) -> list[dict[str, Any]]:
        """사람이 고친 칸 (칸 키, 고친 사람 이름, 일시)."""
        e = RcaReportFieldEdit
        stmt = (
            select(e.field_key, e.editor_id, e.edited_at, People.person_name)
            .join(People, People.person_id == e.editor_id)
            .where(e.rca_id == rca_id)
        )
        return [dict(r) for r in (await self._session.execute(stmt)).mappings()]

    async def record_field_edits(self, rca_id: int, keys: Iterable[str], editor_id: int) -> None:
        """고친 칸 기록. 이미 있으면 고친 사람·일시만 바꾼다."""
        rows = [{"rca_id": rca_id, "field_key": k, "editor_id": editor_id} for k in keys]
        if not rows:
            return
        stmt = pg_insert(RcaReportFieldEdit).values(rows)
        stmt = stmt.on_conflict_do_update(
            constraint="rca_report_field_edit_pkey",
            set_={"editor_id": stmt.excluded.editor_id, "edited_at": func.localtimestamp()},
        )
        await self._session.execute(stmt)

    async def update_report_fields(self, rca_id: int, values: dict[str, Any]) -> None:
        if values:
            await self._session.execute(
                update(RcaReport).where(RcaReport.rca_id == rca_id).values(**values)
            )

    async def update_cause_desc(self, rca_id: int, cause_no: int, cause_desc: str) -> None:
        await self._session.execute(
            update(RcaRootCause)
            .where(RcaRootCause.rca_id == rca_id, RcaRootCause.cause_no == cause_no)
            .values(cause_desc=cause_desc)
        )

    async def save_report(
        self,
        *,
        incident_id: int,
        rca_no: str,
        investigator_id: int,
        started_at: datetime,
        fields: dict[str, str | None],
    ) -> RcaReport:
        """incident당 1개. 이미 있으면 사람이 고친 칸(rca_report_field_edit)은 그대로 둔다."""
        report = await self.get_report(incident_id)
        if report is None:
            report = RcaReport(
                rca_no=rca_no,
                incident_id=incident_id,
                investigator_id=investigator_id,
                started_at=started_at,
                **fields,
            )
            self._session.add(report)
            await self._session.flush()
            return report
        edited = await self.edited_field_keys(report.rca_id)
        for key, value in fields.items():
            if key not in edited:
                setattr(report, key, value)
        await self._session.flush()
        return report

    async def replace_analysis(
        self,
        rca_id: int,
        hypotheses: Sequence[HypothesisOutcome],
        root_causes: Sequence[RootCauseResult],
        evidence_rows: Sequence[EvidenceRow],
    ) -> None:
        """분석 결과를 새로 쓴다. 근본원인 칸의 편집 기록(root_cause:*)도 함께 초기화."""
        for model in (RcaRootCause, RcaFiveWhy, RcaDataSource, RcaHypothesis):
            await self._session.execute(delete(model).where(model.rca_id == rca_id))
        await self._session.execute(
            delete(RcaReportFieldEdit).where(
                RcaReportFieldEdit.rca_id == rca_id,
                RcaReportFieldEdit.field_key.like("root_cause:%"),
            )
        )

        ids: dict[str, int] = {}
        if hypotheses:
            rows = await self._session.execute(
                insert(RcaHypothesis).returning(
                    RcaHypothesis.hypothesis_code, RcaHypothesis.hypothesis_id
                ),
                [
                    {
                        "rca_id": rca_id,
                        "hypothesis_code": h.code,
                        "hypothesis_text": h.statement,
                        "review_status": h.review_status,
                        "category_6m": h.category_6m,
                        "title": h.title[:100],
                        "key_value": h.key_value[:50] if h.key_value else None,
                        "priority": h.priority,
                        "score": Decimal(str(round(h.score, 3))),
                        "rationale": h.rationale,
                    }
                    for h in hypotheses
                ],
            )
            ids = {code: hid for code, hid in rows.all()}

        whys = [
            {
                "hypothesis_id": ids[h.code],
                "rca_id": rca_id,
                "why_seq": w.seq,
                "question": w.question,
                "answer": w.answer,
                "confirmation": w.confirmation,
                "evidence": [e.model_dump(mode="json") for e in w.evidence],
            }
            for h in hypotheses
            for w in h.whys
        ]
        if whys:
            await self._session.execute(insert(RcaFiveWhy), whys)

        if root_causes:
            await self._session.execute(
                insert(RcaRootCause),
                [
                    {
                        "cause_no": r.cause_no,
                        "rca_id": rca_id,
                        "category_6m": r.category_6m,
                        "cause_desc": r.cause_desc,
                        "adoption_evidence": r.adoption_evidence,
                        "hypothesis_id": ids.get(r.primary_code),
                    }
                    for r in root_causes
                ],
            )

        if evidence_rows:
            await self._session.execute(
                insert(RcaDataSource),
                [{"rca_id": rca_id, **row.model_dump()} for row in evidence_rows],
            )

    async def list_hypotheses(self, rca_id: int) -> list[RcaHypothesis]:
        stmt = (
            select(RcaHypothesis)
            .where(RcaHypothesis.rca_id == rca_id)
            .order_by(RcaHypothesis.priority.asc().nulls_last(), RcaHypothesis.hypothesis_id)
        )
        return list(await self._session.scalars(stmt))

    async def list_five_whys(self, rca_id: int) -> list[RcaFiveWhy]:
        stmt = (
            select(RcaFiveWhy)
            .where(RcaFiveWhy.rca_id == rca_id)
            .order_by(RcaFiveWhy.hypothesis_id, RcaFiveWhy.why_seq)
        )
        return list(await self._session.scalars(stmt))

    async def list_root_causes(self, rca_id: int) -> list[RcaRootCause]:
        stmt = (
            select(RcaRootCause)
            .where(RcaRootCause.rca_id == rca_id)
            .order_by(RcaRootCause.cause_no)
        )
        return list(await self._session.scalars(stmt))

    async def list_data_sources(
        self, rca_id: int, *, categories: Iterable[str] | None = None
    ) -> list[RcaDataSource]:
        stmt = select(RcaDataSource).where(RcaDataSource.rca_id == rca_id)
        if categories is not None:
            stmt = stmt.where(RcaDataSource.category_6m.in_(list(categories)))
        stmt = stmt.order_by(
            RcaDataSource.factor_order.asc().nulls_last(), RcaDataSource.data_source_id
        )
        return list(await self._session.scalars(stmt))


def _error_step(text_: str) -> dict[str, Any]:
    return {
        "stage": 0,
        "text": text_,
        "at": datetime.now(UTC).isoformat(),
        "data": {"event": "error"},
    }
