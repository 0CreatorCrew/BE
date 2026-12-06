"""보고서 관리 테스트 공용 시드: 사건 1건(B8 타정 수율 일탈) + 배치 담당자 계정.

배치 B1~B8 데이터는 `test_investigation_context._seed`를 그대로 쓴다.
"""

from sqlalchemy import update

from app.db import Database
from app.models import IncidentReport
from app.services.report_workflow import INCIDENT_REVIEW, ROLE_ENGINEER, ROLE_QA
from tests.db.accounts import add_accounts
from tests.db.test_investigation_context import N_BATCHES, TABLETING, _seed

INCIDENT = 1
INCIDENT_NO = "INC-2021-0122-851"
INCIDENT_ORDER = N_BATCHES
STEP = TABLETING

ENGINEER = 11
"""이 배치를 맡은 공정 엔지니어."""
OTHER_ENGINEER = 12
"""배치를 맡지 않은 공정 엔지니어."""
QA = 21
"""이 배치를 맡은 품질 담당자."""
OTHER_QA = 22
"""배치를 맡지 않은 품질 담당자."""


async def prepare_incident(
    db: Database, *, status: str = INCIDENT_REVIEW, **values: object
) -> None:
    """사건 시드 + 역할별 계정 + 담당자 지정. `values`로 발생보고서 칸을 덮어쓴다."""
    await _seed(db)
    await add_accounts(db, ENGINEER, OTHER_ENGINEER, role=ROLE_ENGINEER)
    await add_accounts(db, QA, OTHER_QA, role=ROLE_QA)
    async with db.transaction() as session:
        await session.execute(
            update(IncidentReport)
            .where(IncidentReport.incident_id == INCIDENT)
            .values(status=status, engineer_id=ENGINEER, qa_id=QA, **values)
        )
