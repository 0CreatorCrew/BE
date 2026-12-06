"""보고서 관리 테스트 공용 시드: 사건 1건(B8 타정 수율 일탈) + 배치 담당자 계정.

배치 B1~B8 데이터는 `test_investigation_context._seed`를 그대로 쓴다.
"""

from datetime import date, datetime

from sqlalchemy import insert, update

from app.db import Database
from app.models import CapaAction, CapaPlan, IncidentReport, RcaReport, RcaRootCause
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


RCA = 1
RCA_NO = "RCA-2021-0122-851"
CAPA = 1
CAPA_NO = "CAPA-2021-0122-851"


async def add_incident(
    db: Database,
    incident_id: int,
    order_id: int,
    *,
    incident_no: str,
    status: str = INCIDENT_REVIEW,
    incident_type: str = "수율 일탈",
    engineer_id: int | None = ENGINEER,
    qa_id: int | None = QA,
) -> None:
    """같은 시드 배치(타정 공정)에 사건을 더 만든다 (목록·필터 테스트)."""
    async with db.transaction() as session:
        await session.execute(
            insert(IncidentReport).values(
                incident_id=incident_id,
                incident_no=incident_no,
                incident_type=incident_type,
                occurred_from=datetime(2021, 1, 1),
                discovered_at=datetime(2021, 1, 1),
                compare_batch_count=7,
                process_boundary="-",
                yield_lower_limit=97.684,
                occurrence_detail="-",
                step_no=STEP,
                order_id=order_id,
                status=status,
                engineer_id=engineer_id,
                qa_id=qa_id,
            )
        )


async def add_rca(
    db: Database, *, incident_id: int = INCIDENT, rca_id: int = RCA, rca_no: str = RCA_NO
) -> None:
    """RCA 보고서 + 근본원인 R1 (설비)."""
    async with db.transaction() as session:
        session.add(
            RcaReport(
                rca_id=rca_id,
                rca_no=rca_no,
                started_at=datetime(2021, 1, 23, 9),
                incident_id=incident_id,
                investigator_id=ENGINEER,
            )
        )
        await session.flush()
        session.add(
            RcaRootCause(
                cause_no=1,
                rca_id=rca_id,
                category_6m="설비",
                cause_desc="타정기 셋업이 길어져 시동 폐기가 늘었다",
                adoption_evidence="셋업 212분 (평소 48분)",
            )
        )


async def add_capa(
    db: Database,
    *,
    rca_id: int = RCA,
    capa_id: int = CAPA,
    capa_no: str = CAPA_NO,
    action_statuses: tuple[str, str] = ("진행 중", "미착수"),
) -> None:
    """CAPA 계획 + R1의 시정조치·예방조치 (상태는 `action_statuses` 순서)."""
    async with db.transaction() as session:
        session.add(
            CapaPlan(
                capa_id=capa_id,
                capa_no=capa_no,
                plan_version="v1.0",
                written_date=date(2021, 1, 25),
                rca_id=rca_id,
                owner_id=QA,
            )
        )
        await session.flush()
        session.add_all(
            CapaAction(
                action_type=action_type,
                cause_no=1,
                rca_id=rca_id,
                risk_desc="셋업 장기화",
                action_desc=desc,
                scope="타정기 2",
                department="생산팀",
                due_date=date(2021, 2, 28),
                eval_metric="시동 폐기 수",
                eval_scope="조치 후 3배치",
                eval_period="1개월",
                acceptance_criteria="시동 폐기 10000정 이하",
                status=status,
                assignee_id=ENGINEER,
            )
            for action_type, desc, status in zip(
                ("시정조치", "예방조치"),
                ("펀치 셋업 절차 개정", "셋업 시간 모니터링"),
                action_statuses,
                strict=True,
            )
        )
