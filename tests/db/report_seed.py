"""보고서 관리 테스트 공용 시드: 사건 1건(B8 타정 수율 일탈) + 배치 담당자 계정.

배치 B1~B8 데이터는 `test_investigation_context._seed`를 그대로 쓴다.
"""

from datetime import date, datetime, timedelta

from sqlalchemy import func, insert, select, update

from app.db import Database
from app.models import (
    BatchRecord,
    BrStep,
    CapaAction,
    CapaActionRevision,
    CapaEvalBatch,
    CapaPlan,
    IncidentReport,
    ManufacturingOrder,
    MoStep,
    Notification,
    RcaDataSource,
    RcaFiveWhy,
    RcaHypothesis,
    RcaReport,
    RcaRootCause,
)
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


async def notices(db: Database) -> list[tuple[str, int]]:
    """저장된 알림 (유형, 수신자), 만든 순서대로."""
    n = Notification
    stmt = select(n.notification_type, n.recipient_id).order_by(n.notification_id)
    async with db.transaction() as session:
        return [(kind, person_id) for kind, person_id in await session.execute(stmt)]


ENGINEER_ALERTS = [
    ("수율 일탈", "incident"),
    ("RCA 보고서 작성 완료", "rca"),
    ("RCA 보고서 승인 완료", "rca"),
    ("CAPA 분석 완료", "capa"),
    ("CAPA 분석 승인 완료", "capa"),
    ("조치 수행·유효성 평가 완료", "effectiveness"),
    ("CAPA 보고서 승인 완료", "capa"),
    ("완료보고서 승인 완료", "completion"),
]
"""발생부터 종결까지 공정 엔지니어가 받는 알림 (화면 이름, 버튼이 여는 보고서), 받는 순서대로."""
QA_ALERTS = [ENGINEER_ALERTS[i] for i in (0, 1, 3, 5)]
"""품질 담당자가 받는 알림: 수율 일탈과 Agent 작업 완료만."""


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
    """RCA 보고서 + 가설 2개(H1 설비 채택, H2 환경 미확인) + H1의 5 Why 1행 + 근본원인 R1."""
    h1, h2 = rca_id * 10 + 1, rca_id * 10 + 2
    async with db.transaction() as session:
        session.add(
            RcaReport(
                rca_id=rca_id,
                rca_no=rca_no,
                started_at=datetime(2021, 1, 23, 9),
                incident_id=incident_id,
                investigator_id=ENGINEER,
                five_why="R1 셋업 장기화",
            )
        )
        await session.flush()
        session.add_all(
            [
                RcaHypothesis(
                    hypothesis_id=h1,
                    rca_id=rca_id,
                    hypothesis_code="H1",
                    hypothesis_text="셋업이 길어져 시동 폐기가 늘었다",
                    review_status="채택",
                    category_6m="설비",
                    title="셋업 장기화",
                    priority=1,
                ),
                RcaHypothesis(
                    hypothesis_id=h2,
                    rca_id=rca_id,
                    hypothesis_code="H2",
                    hypothesis_text="온습도 기록 없음",
                    review_status="미확인",
                    category_6m="환경",
                    title="작업실 온습도",
                    priority=2,
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                RcaFiveWhy(
                    hypothesis_id=h1,
                    rca_id=rca_id,
                    why_seq=1,
                    question="왜 수율이 낮았나",
                    answer="시동 폐기가 평소의 4배였다",
                    confirmation="확인",
                    evidence=[{"kind": "stat", "summary": "z=4.1"}],
                ),
                RcaRootCause(
                    cause_no=1,
                    rca_id=rca_id,
                    category_6m="설비",
                    cause_desc="타정기 셋업이 길어져 시동 폐기가 늘었다",
                    adoption_evidence="셋업 212분 (평소 48분)",
                    hypothesis_id=h1,
                ),
            ]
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


async def add_capa_revision(
    db: Database,
    *,
    action_type: str = "시정조치",
    stage: str = "초안",
    revision: int = 1,
    rationale: str = "셋업 장기화가 확인됐다",
    evidence: list[dict] | None = None,
    approved: bool = True,
    rca_id: int = RCA,
    cause_no: int = 1,
) -> None:
    """CAPA Agent 검토 이력 한 버전: 검토 대기(내용) 행 + (approved면) 승인 행.

    실제 흐름처럼 승인 행에는 내용이 없고 같은 revision만 가리킨다.
    """
    async with db.transaction() as session:
        seq = (
            await session.scalar(
                select(func.count()).where(
                    CapaActionRevision.rca_id == rca_id,
                    CapaActionRevision.cause_no == cause_no,
                    CapaActionRevision.action_type == action_type,
                    CapaActionRevision.stage == stage,
                )
            )
            or 0
        )
        key = {"rca_id": rca_id, "cause_no": cause_no, "action_type": action_type, "stage": stage}
        session.add(
            CapaActionRevision(
                **key,
                seq=seq + 1,
                revision=revision,
                status="검토 대기",
                action_desc="펀치 셋업 절차 개정",
                scope="타정기 2",
                rationale=rationale,
                evidence=evidence or [],
            )
        )
        if approved:
            session.add(CapaActionRevision(**key, seq=seq + 2, revision=revision, status="승인"))


FOLLOWUP_ORDER = 9
"""조치 후 평가 배치 B9 (같은 제품·타정 공정, B8 다음 날)."""


async def add_followup_batch(
    db: Database, order_id: int = FOLLOWUP_ORDER, *, yield_pct: float = 98.9
) -> None:
    """후속 배치 1개 (제조지시·공정 기준·기록서·타정 기록)."""
    async with db.transaction() as session:
        await session.execute(
            insert(ManufacturingOrder).values(
                order_id=order_id,
                ps_id=1,
                batch_no=f"B{order_id}",
                batch_size=1,
                batch_size_unit="정",
                campaign_id=1,
            )
        )
        await session.execute(
            insert(MoStep).values(
                step_no=STEP, order_id=order_id, yield_lower_limit=97.684, process_id=STEP
            )
        )
        await session.execute(insert(BatchRecord).values(record_id=order_id, order_id=order_id))
        await session.execute(
            insert(BrStep).values(
                step_no=STEP,
                order_id=order_id,
                yield_pct=yield_pct,
                startup_waste_count=6000,
                work_start=datetime(2021, 1, 1, 12) + timedelta(days=order_id),
                work_end=datetime(2021, 1, 2, 4) + timedelta(days=order_id),
            )
        )


async def add_eval_batch(
    db: Database,
    order_id: int = FOLLOWUP_ORDER,
    *,
    action_type: str = "시정조치",
    rca_id: int = RCA,
) -> None:
    async with db.transaction() as session:
        await session.execute(
            insert(CapaEvalBatch).values(
                action_type=action_type,
                cause_no=1,
                rca_id=rca_id,
                step_no=STEP,
                order_id=order_id,
            )
        )
        # 평가 배치 = Agent 유효성 평가가 승인됨 → 조치마다 평가 결과
        await session.execute(
            update(CapaAction)
            .where(CapaAction.rca_id == rca_id)
            .values(eval_result="조치 후 수율 회복", effectiveness="유효")
        )


async def add_data_source(db: Database, *, rca_id: int = RCA) -> None:
    """R1과 관련된 조사 데이터 (셋업 폐기) + 관련 없는 행 (보류)."""
    async with db.transaction() as session:
        await session.execute(
            insert(RcaDataSource),
            [
                {
                    "rca_id": rca_id,
                    "source_system": "MES",
                    "data_item": "셋업 폐기",
                    "category_6m": "방법",
                    "current_value": "24254정",
                    "usual_value": "5700정",
                    "factor_order": 1,
                    "related_causes": "R1",
                    "variable_name": "startup_waste_count",
                },
                {
                    "rca_id": rca_id,
                    "source_system": "LIMS",
                    "data_item": "주성분 로트",
                    "category_6m": "자재",
                    "related_causes": "보류",
                },
            ],
        )
