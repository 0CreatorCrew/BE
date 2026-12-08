"""보고서 관리 목록의 변경 구독 (SSE).

DB에 커밋된 목록 행만 비교하므로 어느 워커가 사건을 바꿔도 같은 결과다.
"""

from collections.abc import AsyncIterator

from app.core.config import Settings
from app.db import Database
from app.repositories.incident_repository import IncidentRepository, Row
from app.schemas.incident import IncidentListEvent
from app.services.background import watch_snapshots


class IncidentWatchService:
    def __init__(self, database: Database, settings: Settings) -> None:
        self._database = database
        self._settings = settings

    async def watch(self, person_id: int) -> AsyncIterator[IncidentListEvent | None]:
        """내 목록의 변경 구독. 연결 직후 1번, 이후 목록이 바뀔 때마다. `None`은 연결 유지 신호.

        비교 기준은 첫 이벤트를 보내기 전에 읽는다. 화면이 첫 이벤트를 받아 목록을 조회한 뒤의
        변경은 모두 기준과 달라지므로 빠지지 않는다.
        """

        async def poll(seen: list[Row]) -> tuple[list[Row], IncidentListEvent] | None:
            rows = await self._read(person_id)
            return None if rows == seen else (rows, IncidentListEvent())

        return watch_snapshots(
            await self._read(person_id),
            IncidentListEvent(),
            poll,
            interval=self._settings.INCIDENT_POLL_SECONDS,
            active=lambda _: True,
        )

    async def _read(self, person_id: int) -> list[Row]:
        async with self._database.transaction() as session:
            return await IncidentRepository(session).list_assigned(person_id)
