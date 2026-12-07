"""완료보고서 조회·저장. 사건(발생보고서)당 1건."""

from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CompletionReport


class CompletionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, incident_id: int) -> CompletionReport | None:
        return await self._session.scalar(
            select(CompletionReport).where(CompletionReport.incident_id == incident_id)
        )

    async def insert_draft(self, *, incident_id: int, completion_no: str, writer_id: int) -> None:
        """작성 전 초안. 최종 처분·QA 검토 의견은 NOT NULL이라 빈 값, 작성 완료 때 확인한다."""
        self._session.add(
            CompletionReport(
                incident_id=incident_id,
                completion_no=completion_no,
                writer_id=writer_id,
                written_at=func.localtimestamp(),
                final_disposition="",
                qa_review_comment="",
            )
        )
        await self._session.flush()

    async def update(self, incident_id: int, values: dict[str, Any]) -> None:
        if values:
            await self._session.execute(
                update(CompletionReport)
                .where(CompletionReport.incident_id == incident_id)
                .values(**values)
            )
