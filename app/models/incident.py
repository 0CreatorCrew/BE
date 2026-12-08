"""발생보고서, 완료보고서, RCA, CAPA(배치 연결 포함)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

INCIDENT_STATUSES = (
    "발생보고서 작성 중",
    "발생보고서 확인 중",
    "RCA 진행 중",
    "RCA 보고서 작성 중",
    "RCA 보고서 검토 중",
    "CAPA 진행 중",
    "CAPA 보고서 작성 중",
    "완료보고서 작성 중",
    "완료",
)
"""incident_report.status 값. 순서대로 진행한다 (schema.sql CHECK와 같은 값)."""

INCIDENT_TYPES = ("수율 이상", "수율 일탈")
"""incident_report.incident_type 저장값. 화면 이름(수율 이상 → 이상 추세)은 API에서 바꾼다."""

CATEGORIES_6M = ("자재", "설비", "방법", "측정", "인력", "환경")
"""6M 범주 값 (rca_hypothesis, rca_data_source CHECK와 같은 값)."""

HYPOTHESIS_REVIEW_STATUSES = ("채택", "보류", "기각", "미확인")
"""rca_hypothesis.review_status 값."""

FIVE_WHY_CONFIRMATIONS = ("확인", "추정")
"""rca_five_why.confirmation 값. 확인은 기록·통계·문서 근거가 있을 때만."""

RCA_AGENT_RUN_STATUSES = ("running", "done", "failed", "cancelled")
"""rca_agent_run.status 값."""

CAPA_AGENT_RUN_STATUSES = ("running", "done", "failed", "cancelled")
"""capa_agent_run.status 값."""

CAPA_ACTION_TYPES = ("시정조치", "예방조치")
"""capa_action.action_type 저장값. 화면의 CA·PA는 API에서 바꾼다."""

CAPA_REVISION_STAGES = ("초안", "평가 계획", "유효성 평가")
"""capa_action_revision.stage 값. 단계마다 승인을 따로 받는다."""

CAPA_REVISION_STATUSES = ("검토 대기", "승인", "반려")
"""capa_action_revision.status 값."""

CAPA_EFFECTIVENESS = ("유효", "미흡", "판단 보류")
"""capa_action_revision.effectiveness 값 (capa_action.effectiveness와 같다)."""

CRITERIA_BASES = ("수율", "공정 변수", "기록·절차")
"""capa_action.criteria_basis 값 (합격기준의 성격). NULL = 이전 데이터, 수율로 본다."""

CAPA_ACTION_STATUSES = ("미착수", "진행 중", "완료", "보류")
"""capa_action.status 값."""

CAPA_ACTION_DONE = "완료"
"""capa_action.status 완료 값."""

FINAL_DISPOSITIONS = ("출하 승인", "폐기", "재가공")
"""completion_report.final_disposition 값. 초안은 NULL."""

OVERALL_JUDGMENTS = ("효과적", "미흡", "추가 관찰")
"""capa_effectiveness_review.overall_judgment 값 (유효성 평가 종합 판정)."""


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class IncidentReport(Base):
    """발생보고서"""

    __tablename__ = "incident_report"
    __table_args__ = (
        PrimaryKeyConstraint("incident_id", name="incident_report_pkey"),
        ForeignKeyConstraint(
            ["reporter_id"], ["people.person_id"], name="incident_report_reporter_id_fkey"
        ),
        ForeignKeyConstraint(
            ["initial_action_person_id"],
            ["people.person_id"],
            name="incident_report_initial_action_person_id_fkey",
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="incident_report_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["equipment_id"], ["equipment.equipment_id"], name="incident_report_equipment_id_fkey"
        ),
        ForeignKeyConstraint(
            ["approver_id"], ["people.person_id"], name="incident_report_approver_id_fkey"
        ),
        ForeignKeyConstraint(
            ["engineer_id"], ["people.person_id"], name="incident_report_engineer_id_fkey"
        ),
        ForeignKeyConstraint(["qa_id"], ["people.person_id"], name="incident_report_qa_id_fkey"),
        UniqueConstraint("incident_no", name="incident_report_incident_no_key"),
        CheckConstraint(
            _in("incident_type", INCIDENT_TYPES),
            name="incident_type",  # 규칙 적용 후 incident_report_incident_type_check
        ),
        CheckConstraint(
            "yield_calc_basis IN ('MASS', 'COUNT')",
            name="yield_calc_basis",  # 규칙 적용 후 incident_report_yield_calc_basis_check
        ),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{v}'" for v in INCIDENT_STATUSES) + ")",
            name="status",  # 규칙 적용 후 incident_report_status_check
        ),
        Index("incident_report_order_id_idx", "order_id"),
    )

    incident_id: Mapped[int] = mapped_column(Integer, comment="발생보고서 ID")
    incident_no: Mapped[str] = mapped_column(String(50), comment="문서번호")
    incident_type: Mapped[str] = mapped_column(String(10), comment="발생 유형")
    occurred_from: Mapped[datetime] = mapped_column(DateTime, comment="발생 시작 일시")
    occurred_to: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="발생 종료 일시"
    )
    discovered_at: Mapped[datetime] = mapped_column(DateTime, comment="최초 발견 일시")
    reported_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="보고 일시"
    )
    department: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="관할 부서")
    compare_batch_count: Mapped[int] = mapped_column(Integer, comment="비교 배치 수")
    compare_avg_yield: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True, comment="비교 배치 평균 수율(%)"
    )
    input_mass_kg: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2), nullable=True, comment="투입 질량(kg)"
    )
    recovered_mass_kg: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2), nullable=True, comment="회수 질량(kg)"
    )
    process_boundary: Mapped[str] = mapped_column(Text, comment="공정 경계")
    yield_lower_limit: Mapped[Decimal] = mapped_column(Numeric(6, 3), comment="허용범위 하한(%)")
    yield_upper_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 3), nullable=True, comment="허용범위 상한(%)"
    )
    field_check_result: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="현장 점검 결과"
    )
    occurrence_detail: Mapped[str] = mapped_column(Text, comment="발생 내용 상세")
    initial_assessment: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="초기 원인 추정, 공정 및 제품 품질 영향"
    )
    initial_action: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="초기 조치 내용"
    )
    initial_action_from: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="초기 조치 시작 일시"
    )
    initial_action_to: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="초기 조치 종료 일시"
    )
    initial_action_done: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), comment="초기 조치 완료 여부"
    )
    disposition: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="제품 처분 상태"
    )
    disposition_note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="처분 비고")
    reporter_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="보고자 ID")
    initial_action_person_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="초기 조치 담당자 ID"
    )
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    equipment_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="장비 ID")
    yield_calc_basis: Mapped[str] = mapped_column(
        String(10), server_default=text("'MASS'"), comment="수율 계산 방식"
    )
    status: Mapped[str] = mapped_column(
        String(20), server_default=text("'발생보고서 작성 중'"), comment="진행 상태"
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="승인 일시"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
        comment="최근 갱신 일시",
    )
    approver_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="승인자 ID")
    engineer_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="담당 공정 엔지니어 ID"
    )
    qa_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="담당 품질 담당자 ID")


class IncidentLoss(Base):
    """발생보고서별 손실 내역"""

    __tablename__ = "incident_loss"
    __table_args__ = (
        PrimaryKeyConstraint("loss_seq", "incident_id", name="incident_loss_pkey"),
        ForeignKeyConstraint(
            ["incident_id"], ["incident_report.incident_id"], name="incident_loss_incident_id_fkey"
        ),
    )

    loss_seq: Mapped[int] = mapped_column(Integer, comment="손실 순번")
    incident_id: Mapped[int] = mapped_column(Integer, comment="발생보고서 ID")
    loss_type: Mapped[str] = mapped_column(String(50), comment="손실 유형")
    loss_mass_kg: Mapped[Decimal] = mapped_column(Numeric(10, 2), comment="손실 질량(kg)")


class CompletionReport(Base):
    """완료보고서"""

    __tablename__ = "completion_report"
    __table_args__ = (
        PrimaryKeyConstraint("completion_id", name="completion_report_pkey"),
        ForeignKeyConstraint(
            ["incident_id"],
            ["incident_report.incident_id"],
            name="completion_report_incident_id_fkey",
        ),
        ForeignKeyConstraint(
            ["writer_id"], ["people.person_id"], name="completion_report_writer_id_fkey"
        ),
        ForeignKeyConstraint(
            ["qa_approver_id"], ["people.person_id"], name="completion_report_qa_approver_id_fkey"
        ),
        UniqueConstraint("completion_no", name="completion_report_completion_no_key"),
        UniqueConstraint("incident_id", name="completion_report_incident_id_key"),
        CheckConstraint(_in("final_disposition", FINAL_DISPOSITIONS), name="final_disposition"),
    )

    completion_id: Mapped[int] = mapped_column(Integer, comment="완료보고서 ID")
    completion_no: Mapped[str] = mapped_column(String(50), comment="문서번호")
    written_at: Mapped[datetime] = mapped_column(DateTime, comment="작성 일시")
    final_disposition: Mapped[str | None] = mapped_column(String(20), comment="최종 처분 상태")
    qa_review_comment: Mapped[str | None] = mapped_column(Text, comment="QA 검토 의견")
    qa_approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="QA 종결 승인 일시"
    )
    incident_id: Mapped[int] = mapped_column(Integer, comment="발생보고서 ID")
    writer_id: Mapped[int] = mapped_column(Integer, comment="작성자 ID")
    qa_approver_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="QA 승인자 ID"
    )


class RcaReport(Base):
    """RCA 보고서"""

    __tablename__ = "rca_report"
    __table_args__ = (
        PrimaryKeyConstraint("rca_id", name="rca_report_pkey"),
        ForeignKeyConstraint(
            ["incident_id"], ["incident_report.incident_id"], name="rca_report_incident_id_fkey"
        ),
        ForeignKeyConstraint(
            ["investigator_id"], ["people.person_id"], name="rca_report_investigator_id_fkey"
        ),
        UniqueConstraint("rca_no", name="rca_report_rca_no_key"),
        UniqueConstraint("incident_id", name="rca_report_incident_id_key"),
    )

    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    rca_no: Mapped[str] = mapped_column(String(50), comment="RCA 번호")
    department: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="담당부서")
    started_at: Mapped[datetime] = mapped_column(DateTime, comment="조사 시작 일시")
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="조사 종료 일시"
    )
    investigation_scope: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="조사 기간 및 비교 범위"
    )
    observed_problem: Mapped[str | None] = mapped_column(Text, nullable=True, comment="관찰된 문제")
    fishbone_image_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="6M 특성요인도 이미지"
    )
    other_hypotheses: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="기타 가설 검토 결과"
    )
    evidence_ref: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="상세 조사 기록 및 검증 근거"
    )
    five_why: Mapped[str | None] = mapped_column(Text, nullable=True, comment="5Why 분석 경로")
    limitations: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="조사 한계 및 추가 확인"
    )
    incident_id: Mapped[int] = mapped_column(Integer, comment="발생보고서 ID")
    investigator_id: Mapped[int] = mapped_column(Integer, comment="조사 담당자 ID")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
        comment="최근 갱신 일시",
    )


class RcaDataSource(Base):
    """RCA 조사 데이터"""

    __tablename__ = "rca_data_source"
    __table_args__ = (
        PrimaryKeyConstraint("data_source_id", name="rca_data_source_pkey"),
        ForeignKeyConstraint(["rca_id"], ["rca_report.rca_id"], name="rca_data_source_rca_id_fkey"),
        UniqueConstraint("rca_id", "source_system", "data_item", name="rca_data_source_rca_id_key"),
        CheckConstraint(
            "source_system IN ('MES', 'LIMS', 'QMS', '설비 이력', '기타')",
            name="source_system",  # 규칙 적용 후 rca_data_source_source_system_check
        ),
        CheckConstraint(_in("category_6m", CATEGORIES_6M), name="category_6m"),
        CheckConstraint("factor_order BETWEEN 1 AND 6", name="factor_order"),
    )

    data_source_id: Mapped[int] = mapped_column(Integer, comment="조사 데이터 ID")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    source_system: Mapped[str] = mapped_column(String(20), comment="조사 시스템")
    data_item: Mapped[str] = mapped_column(String(50), comment="조사 항목")
    data_detail: Mapped[str | None] = mapped_column(Text, nullable=True, comment="상세 내용")
    category_6m: Mapped[str | None] = mapped_column(String(10), nullable=True, comment="6M 범주")
    current_value: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="이번 값")
    usual_value: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="평소 값")
    factor_order: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="영향을 준 인자 순서"
    )
    related_causes: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="관련 원인 표시값"
    )
    variable_name: Mapped[str | None] = mapped_column(
        String(100), nullable=True, comment="분석 변수 이름"
    )


class RcaHypothesis(Base):
    """RCA 가설"""

    __tablename__ = "rca_hypothesis"
    __table_args__ = (
        PrimaryKeyConstraint("hypothesis_id", "rca_id", name="rca_hypothesis_pkey"),
        ForeignKeyConstraint(["rca_id"], ["rca_report.rca_id"], name="rca_hypothesis_rca_id_fkey"),
        UniqueConstraint("rca_id", "hypothesis_code", name="rca_hypothesis_rca_id_key"),
        CheckConstraint(_in("review_status", HYPOTHESIS_REVIEW_STATUSES), name="review_status"),
        CheckConstraint(_in("category_6m", CATEGORIES_6M), name="category_6m"),
        CheckConstraint("priority >= 1", name="priority"),
        CheckConstraint("score BETWEEN 0 AND 1", name="score"),
    )

    hypothesis_id: Mapped[int] = mapped_column(
        Integer, server_default=FetchedValue(), comment="가설 ID"
    )
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    hypothesis_code: Mapped[str] = mapped_column(String(50), comment="가설 코드")
    hypothesis_text: Mapped[str] = mapped_column(Text, comment="가설 내용")
    review_status: Mapped[str] = mapped_column(String(20), comment="리뷰 상태")
    category_6m: Mapped[str | None] = mapped_column(String(10), nullable=True, comment="6M 범주")
    title: Mapped[str | None] = mapped_column(String(100), nullable=True, comment="짧은 이름")
    key_value: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="대표 값")
    priority: Mapped[int | None] = mapped_column(SmallInteger, nullable=True, comment="우선순위")
    score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3), nullable=True, comment="근거 점수")
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True, comment="판정 이유")


class RcaRootCause(Base):
    """RCA 근본원인"""

    __tablename__ = "rca_root_cause"
    __table_args__ = (
        PrimaryKeyConstraint("cause_no", "rca_id", name="rca_root_cause_pkey"),
        ForeignKeyConstraint(["rca_id"], ["rca_report.rca_id"], name="rca_root_cause_rca_id_fkey"),
        ForeignKeyConstraint(
            ["hypothesis_id", "rca_id"],
            ["rca_hypothesis.hypothesis_id", "rca_hypothesis.rca_id"],
            name="rca_root_cause_hypothesis_id_fkey",
        ),
        CheckConstraint("cause_no BETWEEN 1 AND 18", name="cause_no"),
    )

    cause_no: Mapped[int] = mapped_column(Integer, comment="원인 번호")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    category_6m: Mapped[str] = mapped_column(String(10), comment="6M 범주")
    cause_desc: Mapped[str] = mapped_column(Text, comment="근본원인")
    adoption_evidence: Mapped[str] = mapped_column(Text, comment="채택 이유 및 검증 근거")
    hypothesis_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="검토 가설 ID"
    )


class RcaFiveWhy(Base):
    """RCA 가설별 5 Why"""

    __tablename__ = "rca_five_why"
    __table_args__ = (
        PrimaryKeyConstraint("hypothesis_id", "rca_id", "why_seq", name="rca_five_why_pkey"),
        ForeignKeyConstraint(
            ["hypothesis_id", "rca_id"],
            ["rca_hypothesis.hypothesis_id", "rca_hypothesis.rca_id"],
            name="rca_five_why_hypothesis_id_fkey",
        ),
        CheckConstraint("why_seq BETWEEN 1 AND 5", name="why_seq"),
        CheckConstraint(_in("confirmation", FIVE_WHY_CONFIRMATIONS), name="confirmation"),
    )

    hypothesis_id: Mapped[int] = mapped_column(Integer, comment="가설 ID")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    why_seq: Mapped[int] = mapped_column(Integer, comment="Why 순서")
    question: Mapped[str] = mapped_column(Text, comment="질문")
    answer: Mapped[str] = mapped_column(Text, comment="답")
    confirmation: Mapped[str] = mapped_column(String(4), comment="확인 여부")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), comment="근거 목록"
    )


class RcaReportFieldEdit(Base):
    """RCA 보고서 칸별 수정 기록"""

    __tablename__ = "rca_report_field_edit"
    __table_args__ = (
        PrimaryKeyConstraint("rca_id", "field_key", name="rca_report_field_edit_pkey"),
        ForeignKeyConstraint(
            ["rca_id"], ["rca_report.rca_id"], name="rca_report_field_edit_rca_id_fkey"
        ),
        ForeignKeyConstraint(
            ["editor_id"], ["people.person_id"], name="rca_report_field_edit_editor_id_fkey"
        ),
    )

    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    field_key: Mapped[str] = mapped_column(String(100), comment="칸 키")
    editor_id: Mapped[int] = mapped_column(Integer, comment="마지막으로 고친 사람 ID")
    edited_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="마지막으로 고친 일시"
    )


class RcaAgentRun(Base):
    """RCA Agent 실행 기록"""

    __tablename__ = "rca_agent_run"
    __table_args__ = (
        PrimaryKeyConstraint("run_id", name="rca_agent_run_pkey"),
        ForeignKeyConstraint(
            ["incident_id"], ["incident_report.incident_id"], name="rca_agent_run_incident_id_fkey"
        ),
        UniqueConstraint("incident_id", "run_no", name="rca_agent_run_incident_id_key"),
        CheckConstraint(_in("status", RCA_AGENT_RUN_STATUSES), name="status"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, comment="실행 ID")
    incident_id: Mapped[int] = mapped_column(Integer, comment="발생보고서 ID")
    run_no: Mapped[int] = mapped_column(Integer, comment="실행 회차")
    status: Mapped[str] = mapped_column(String(10), comment="실행 상태")
    started_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="시작 일시"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="종료 일시"
    )
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), comment="한 일 목록"
    )


class CapaPlan(Base):
    """CAPA 계획"""

    __tablename__ = "capa_plan"
    __table_args__ = (
        PrimaryKeyConstraint("capa_id", name="capa_plan_pkey"),
        ForeignKeyConstraint(["rca_id"], ["rca_report.rca_id"], name="capa_plan_rca_id_fkey"),
        ForeignKeyConstraint(["owner_id"], ["people.person_id"], name="capa_plan_owner_id_fkey"),
        ForeignKeyConstraint(
            ["approver_id"], ["people.person_id"], name="capa_plan_approver_id_fkey"
        ),
        UniqueConstraint("capa_no", name="capa_plan_capa_no_key"),
        UniqueConstraint("rca_id", name="capa_plan_rca_id_key"),
    )

    capa_id: Mapped[int] = mapped_column(Integer, comment="CAPA ID")
    capa_no: Mapped[str] = mapped_column(String(50), comment="CAPA 번호")
    plan_version: Mapped[str] = mapped_column(String(10), comment="계획 버전")
    written_date: Mapped[date] = mapped_column(Date, comment="작성일")
    approved_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="계획 승인일")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    owner_id: Mapped[int] = mapped_column(Integer, comment="CAPA 책임자 ID")
    approver_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="계획 승인자 ID"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
        comment="최근 갱신 일시",
    )


class CapaAction(Base):
    """CAPA 조치"""

    __tablename__ = "capa_action"
    __table_args__ = (
        PrimaryKeyConstraint("action_type", "cause_no", "rca_id", name="capa_action_pkey"),
        ForeignKeyConstraint(
            ["cause_no", "rca_id"],
            ["rca_root_cause.cause_no", "rca_root_cause.rca_id"],
            name="capa_action_cause_no_fkey",
        ),
        ForeignKeyConstraint(
            ["assignee_id"], ["people.person_id"], name="capa_action_assignee_id_fkey"
        ),
        CheckConstraint(_in("criteria_basis", CRITERIA_BASES), name="criteria_basis"),
        CheckConstraint(_in("action_type", CAPA_ACTION_TYPES), name="action_type"),
        CheckConstraint(_in("status", CAPA_ACTION_STATUSES), name="status"),
        CheckConstraint(_in("effectiveness", CAPA_EFFECTIVENESS), name="effectiveness"),
    )

    action_type: Mapped[str] = mapped_column(String(10), comment="조치 유형")
    cause_no: Mapped[int] = mapped_column(Integer, comment="원인 번호")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    risk_desc: Mapped[str] = mapped_column(Text, comment="연계 원인 / 위험")
    action_desc: Mapped[str] = mapped_column(Text, comment="조치 내용")
    scope: Mapped[str] = mapped_column(Text, comment="적용 범위")
    department: Mapped[str] = mapped_column(String(50), comment="책임부서")
    due_date: Mapped[date] = mapped_column(Date, comment="완료기한")
    eval_metric: Mapped[str] = mapped_column(Text, comment="평가 지표 / 방법")
    eval_scope: Mapped[str] = mapped_column(Text, comment="관찰 범위 / 데이터")
    eval_period: Mapped[str] = mapped_column(Text, comment="관찰기간 / 주기")
    acceptance_criteria: Mapped[str] = mapped_column(Text, comment="사전 합격기준")
    criteria_basis: Mapped[str | None] = mapped_column(
        String(10), nullable=True, comment="합격기준의 성격"
    )
    status: Mapped[str] = mapped_column(
        String(10), server_default=text("'미착수'"), comment="진행 상태"
    )
    status_updated_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="상태 갱신일"
    )
    actual_done_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="실제 완료일"
    )
    execution_evidence: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="실행 증빙 참조"
    )
    remark: Mapped[str | None] = mapped_column(Text, nullable=True, comment="비고")
    evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="평가 일시"
    )
    eval_result: Mapped[str | None] = mapped_column(Text, nullable=True, comment="평가 결과 / 증빙")
    effectiveness: Mapped[str | None] = mapped_column(
        String(10), nullable=True, comment="유효성 판정"
    )
    judgment_basis: Mapped[str | None] = mapped_column(Text, nullable=True, comment="판정 근거")
    assignee_id: Mapped[int] = mapped_column(Integer, comment="담당자 ID")


class CapaEvalBatch(Base):
    """CAPA 배치 연결"""

    __tablename__ = "capa_eval_batch"
    __table_args__ = (
        PrimaryKeyConstraint(
            "action_type",
            "cause_no",
            "rca_id",
            "step_no",
            "order_id",
            name="capa_eval_batch_pkey",
        ),
        ForeignKeyConstraint(
            ["action_type", "cause_no", "rca_id"],
            ["capa_action.action_type", "capa_action.cause_no", "capa_action.rca_id"],
            name="capa_eval_batch_action_type_fkey",
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="capa_eval_batch_step_no_fkey",
        ),
    )

    action_type: Mapped[str] = mapped_column(String(10), comment="조치 유형")
    cause_no: Mapped[int] = mapped_column(Integer, comment="원인 번호")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")


class CapaAgentRun(Base):
    """CAPA Agent 실행 기록"""

    __tablename__ = "capa_agent_run"
    __table_args__ = (
        PrimaryKeyConstraint("run_id", name="capa_agent_run_pkey"),
        ForeignKeyConstraint(["rca_id"], ["rca_report.rca_id"], name="capa_agent_run_rca_id_fkey"),
        UniqueConstraint("rca_id", "run_no", name="capa_agent_run_rca_id_key"),
        CheckConstraint(_in("status", CAPA_AGENT_RUN_STATUSES), name="status"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(Uuid, comment="실행 ID")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    run_no: Mapped[int] = mapped_column(Integer, comment="실행 회차")
    status: Mapped[str] = mapped_column(String(10), comment="실행 상태")
    started_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="시작 일시"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="종료 일시"
    )
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), comment="한 일 목록"
    )


class CapaActionRevision(Base):
    """CAPA 조치 검토 이력"""

    __tablename__ = "capa_action_revision"
    __table_args__ = (
        PrimaryKeyConstraint(
            "action_type", "cause_no", "rca_id", "stage", "seq", name="capa_action_revision_pkey"
        ),
        ForeignKeyConstraint(
            ["cause_no", "rca_id"],
            ["rca_root_cause.cause_no", "rca_root_cause.rca_id"],
            name="capa_action_revision_cause_no_fkey",
        ),
        ForeignKeyConstraint(
            ["run_id"], ["capa_agent_run.run_id"], name="capa_action_revision_run_id_fkey"
        ),
        ForeignKeyConstraint(
            ["reviewer_id"], ["people.person_id"], name="capa_action_revision_reviewer_id_fkey"
        ),
        CheckConstraint(_in("action_type", CAPA_ACTION_TYPES), name="action_type"),
        CheckConstraint(_in("stage", CAPA_REVISION_STAGES), name="stage"),
        CheckConstraint(_in("effectiveness", CAPA_EFFECTIVENESS), name="effectiveness"),
        CheckConstraint(_in("criteria_basis", CRITERIA_BASES), name="criteria_basis"),
        CheckConstraint(_in("status", CAPA_REVISION_STATUSES), name="status"),
        CheckConstraint("seq >= 1", name="seq"),
        CheckConstraint("revision >= 1", name="revision"),
        CheckConstraint(
            "status <> '반려' OR (reason IS NOT NULL AND btrim(reason) <> '')", name="reason"
        ),
    )

    action_type: Mapped[str] = mapped_column(String(10), comment="조치 유형")
    cause_no: Mapped[int] = mapped_column(Integer, comment="원인 번호")
    rca_id: Mapped[int] = mapped_column(Integer, comment="RCA ID")
    stage: Mapped[str] = mapped_column(String(10), comment="검토 단계")
    seq: Mapped[int] = mapped_column(Integer, comment="이벤트 순번")
    revision: Mapped[int] = mapped_column(Integer, comment="버전")
    status: Mapped[str] = mapped_column(String(10), comment="검토 상태")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True, comment="반려 사유")
    risk_desc: Mapped[str | None] = mapped_column(Text, nullable=True, comment="연계 원인 / 위험")
    action_desc: Mapped[str | None] = mapped_column(Text, nullable=True, comment="조치 내용")
    scope: Mapped[str | None] = mapped_column(Text, nullable=True, comment="적용 범위")
    containment_proposal: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="즉시조치 제안"
    )
    eval_metric: Mapped[str | None] = mapped_column(Text, nullable=True, comment="평가 지표 / 방법")
    eval_scope: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="관찰 범위 / 데이터"
    )
    eval_period: Mapped[str | None] = mapped_column(Text, nullable=True, comment="관찰기간 / 주기")
    acceptance_criteria: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="사전 합격기준 제안"
    )
    criteria_basis: Mapped[str | None] = mapped_column(
        String(10), nullable=True, comment="합격기준의 성격"
    )
    eval_result: Mapped[str | None] = mapped_column(Text, nullable=True, comment="평가 결과 / 증빙")
    effectiveness: Mapped[str | None] = mapped_column(
        String(10), nullable=True, comment="유효성 판정"
    )
    judgment_basis: Mapped[str | None] = mapped_column(Text, nullable=True, comment="판정 근거")
    eval_batches: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB, nullable=True, comment="평가에 쓴 조치 후 배치"
    )
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True, comment="제안 이유")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), comment="근거 목록"
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, comment="실행 ID")
    reviewer_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="검토자 ID")
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=text("CURRENT_TIMESTAMP"), comment="기록 일시"
    )


class CapaEffectivenessReview(Base):
    """CAPA 유효성 평가 (CAPA 1건당 1건, 보고서 단위 종합 평가)"""

    __tablename__ = "capa_effectiveness_review"
    __table_args__ = (
        PrimaryKeyConstraint("capa_id", name="capa_effectiveness_review_pkey"),
        ForeignKeyConstraint(
            ["capa_id"], ["capa_plan.capa_id"], name="capa_effectiveness_review_capa_id_fkey"
        ),
        ForeignKeyConstraint(
            ["reviewer_id"],
            ["people.person_id"],
            name="capa_effectiveness_review_reviewer_id_fkey",
        ),
        CheckConstraint(
            _in("overall_judgment", OVERALL_JUDGMENTS),
            name="overall_judgment",  # 규칙 적용 후 …_overall_judgment_check
        ),
    )

    capa_id: Mapped[int] = mapped_column(Integer, comment="CAPA ID")
    evidence_summary: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="평가 근거 요약"
    )
    review_opinion: Mapped[str | None] = mapped_column(Text, nullable=True, comment="평가 의견")
    overall_judgment: Mapped[str | None] = mapped_column(
        String(10), nullable=True, comment="종합 판정"
    )
    reviewer_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="평가자 ID")
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="유효성 평가 완료 일시"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=text("CURRENT_TIMESTAMP"),
        onupdate=func.now(),
        comment="최근 갱신 일시",
    )
