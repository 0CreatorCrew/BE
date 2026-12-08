"""제조기록서와 공정 기록, 운전 인자, 손실 실적, 원료 투입, 타정기 운전 기록."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class BatchRecord(Base):
    """제조기록서"""

    __tablename__ = "batch_record"
    __table_args__ = (
        PrimaryKeyConstraint("record_id", name="batch_record_pkey"),
        ForeignKeyConstraint(
            ["recorder_id"], ["people.person_id"], name="batch_record_recorder_id_fkey"
        ),
        ForeignKeyConstraint(
            ["order_id"], ["manufacturing_order.order_id"], name="batch_record_order_id_fkey"
        ),
        UniqueConstraint("order_id", name="batch_record_order_id_key"),
    )

    record_id: Mapped[int] = mapped_column(Integer, comment="제조기록서 ID")
    recorder_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="제조기록자 ID")
    mfg_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="제조완료일자")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조지시서 ID")
    batch_yield: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True, comment="배치 수율"
    )


class BrStep(Base):
    """제조기록서별 공정 기록"""

    __tablename__ = "br_step"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "order_id", name="br_step_pkey"),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["mo_step.step_no", "mo_step.order_id"],
            name="br_step_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["operator_id"], ["people.person_id"], name="br_step_operator_id_fkey"
        ),
        ForeignKeyConstraint(
            ["verifier_id"], ["people.person_id"], name="br_step_verifier_id_fkey"
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    operator_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="주요 작업자 ID"
    )
    verifier_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="확인자 ID")
    work_desc: Mapped[str | None] = mapped_column(Text, nullable=True, comment="작업 내용")
    actual_output: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="작업 결과"
    )
    yield_pct: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 3), nullable=True, comment="측정된 수율"
    )
    yield_out_reason: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="수율관리기준 이탈시 사유"
    )
    work_start: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="작업시작 시간"
    )
    work_end: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="작업끝 시간"
    )
    startup_waste_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="셋업 폐기 수량(정)"
    )
    startup_waste_source: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="셋업 폐기 출처"
    )
    reject_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="선별 불량 수량"
    )
    yield_basis_qty: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="수율 분모 수량"
    )
    yield_basis_unit: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="수율 계산 단위"
    )
    yield_basis_type: Mapped[str | None] = mapped_column(
        String(30), nullable=True, comment="수율 분모 유형"
    )


class BrStepEquipment(Base):
    """제조기록서별 공정 사용 장비"""

    __tablename__ = "br_step_equipment"
    __table_args__ = (
        PrimaryKeyConstraint("equipment_id", "step_no", "order_id", name="br_step_equipment_pkey"),
        ForeignKeyConstraint(
            ["equipment_id"], ["equipment.equipment_id"], name="br_step_equipment_equipment_id_fkey"
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="br_step_equipment_step_no_fkey",
        ),
    )

    equipment_id: Mapped[int] = mapped_column(Integer, comment="장비 ID")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")


class BrMaterialUsage(Base):
    """제조기록서 원료 투입량"""

    __tablename__ = "br_material_usage"
    __table_args__ = (
        PrimaryKeyConstraint(
            "record_id", "material_lot_no", "material_id", name="br_material_usage_pkey"
        ),
        ForeignKeyConstraint(
            ["record_id"], ["batch_record.record_id"], name="br_material_usage_record_id_fkey"
        ),
        ForeignKeyConstraint(
            ["material_lot_no", "material_id"],
            ["material_lot.material_lot_no", "material_lot.material_id"],
            name="br_material_usage_material_lot_no_fkey",
        ),
    )

    record_id: Mapped[int] = mapped_column(Integer, comment="공정별 작업기록 ID")
    material_lot_no: Mapped[str] = mapped_column(String(50), comment="원료 로트 번호")
    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")
    production_qty: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="제조단위당 실사용량"
    )
    qty_unit: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="제조단위의 실단위"
    )
    deviation_reason: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="기준량과 다른경우의 사유"
    )
    calculation_basis: Mapped[str | None] = mapped_column(Text, nullable=True, comment="산출 근거")


class BrTabletingLog(Base):
    """제조기록서별 타정기 운전 기록"""

    __tablename__ = "br_tableting_log"
    __table_args__ = (
        PrimaryKeyConstraint(
            "order_id", "step_no", "equipment_id", "sample_seq", name="br_tableting_log_pkey"
        ),
        ForeignKeyConstraint(
            ["equipment_id", "step_no", "order_id"],
            [
                "br_step_equipment.equipment_id",
                "br_step_equipment.step_no",
                "br_step_equipment.order_id",
            ],
            name="br_tableting_log_equipment_id_fkey",
        ),
        CheckConstraint(
            "observed_at_precision IN ('minute', 'second')",
            name="observed_at_precision",  # 규칙 적용 후 br_tableting_log_..._check
        ),
    )

    sample_seq: Mapped[int] = mapped_column(Integer, comment="관측 순번")
    equipment_id: Mapped[int] = mapped_column(Integer, comment="장비 ID")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    tbl_speed: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="타정 속도"
    )
    fom: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="충전 장치 회전 속도"
    )
    main_comp: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="본압축력"
    )
    pre_comp: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="예압축력"
    )
    tbl_fill: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="충전 깊이"
    )
    main_cyl_height: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="본압축 위치 원통부 높이"
    )
    pre_cyl_height: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="예압축 위치 원통부 높이"
    )
    tbl_cyl_height: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="정제 원통부 높이"
    )
    stiffness: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="하부 펀치 강성"
    )
    ejection: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="정제 배출력"
    )
    produced: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="양품 수")
    waste: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="배제 수")
    srel: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 4), nullable=True, comment="주압축력 상대 표준편차(%)"
    )
    observed_at_precision: Mapped[str | None] = mapped_column(
        String(6), nullable=True, comment="원본 관측 시각 정밀도"
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime, comment="관측 시각")


class BrTabletingSummary(Base):
    """제조기록서별 타정 기록 요약"""

    __tablename__ = "br_tableting_summary"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "order_id", name="br_tableting_summary_pkey"),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="br_tableting_summary_step_no_fkey",
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    tbl_speed_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="평균 타정 속도"
    )
    tbl_speed_change_normalized: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="타정 속도 변경 횟수(정규화)"
    )
    tbl_speed_0_duration_normalized: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="속도 0 누적 시간(정규화)"
    )
    total_waste_normalized: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="총 배제 정제 수(정규화)"
    )
    weekend_run: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, comment="주말 운전 여부"
    )
    fom_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="평균 충전장치 회전속도"
    )
    fom_change: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="셋업 충전장치 회전속도 변경 횟수"
    )
    srel_startup_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 SREL 평균"
    )
    srel_production_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="본생산 SREL 평균"
    )
    srel_production_max: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="본생산 SREL 최댓값"
    )
    main_comp_force_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="평균 본압축력"
    )
    main_comp_force_sd: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="본압축력 표준편차"
    )
    main_comp_force_median: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="본압축력 중앙값"
    )
    pre_comp_force_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="평균 예압축력"
    )
    tbl_fill_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="평균 충전 깊이"
    )
    tbl_fill_sd: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="충전 깊이 표준편차"
    )
    cyl_height_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="정제 원통부 높이 평균"
    )
    stiffness_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="하부 펀치 강성 평균"
    )
    stiffness_max: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="하부 펀치 강성 최댓값"
    )
    stiffness_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="하부 펀치 강성 최솟값"
    )
    ejection_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="정제 배출력 평균"
    )
    ejection_max: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="정제 배출력 최댓값"
    )
    ejection_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="정제 배출력 최솟값"
    )
    startup_tbl_fill_range: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 충전 깊이 범위"
    )
    startup_main_comp_force_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 평균 본압축력"
    )
    startup_tbl_fill_mean: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 평균 충전 깊이"
    )
    setup_duration_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 시간(분)"
    )
    setup_stop_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="셋업 중 정지 시간(분)"
    )
    production_stop_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="본생산 중 정지 시간(분)"
    )
    trial_run_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="시운전 횟수(회)"
    )
    stop_reason: Mapped[str | None] = mapped_column(Text, nullable=True, comment="정지 사유")


class BrProcessCondition(Base):
    """제조기록서별 공정 운전 인자"""

    __tablename__ = "br_process_condition"
    __table_args__ = (
        PrimaryKeyConstraint(
            "value_kind",
            "seq",
            "step_no",
            "order_id",
            "param_id",
            name="br_process_condition_pkey",
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="br_process_condition_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["param_id"],
            ["process_param.param_id"],
            name="br_process_condition_param_id_fkey",
        ),
        CheckConstraint(
            "value_kind IN ('설정', '실측')",
            name="value_kind",  # 규칙 적용 후 br_process_condition_value_kind_check
        ),
    )

    value_kind: Mapped[str] = mapped_column(String(10), comment="값 구분")
    seq: Mapped[int] = mapped_column(Integer, autoincrement=False, comment="순번")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    param_id: Mapped[int] = mapped_column(Integer, comment="운전 인자 ID")
    value: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True, comment="값")
    observed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, comment="관측 일시"
    )


STEP_TOTAL = "STEP_TOTAL"
"""br_step_loss.scope_type: 공정 전체 합계 행."""
CHIPPED_LOSS = "깨짐"
"""br_step_loss.loss_type 중 치핑 손실. 유효성 평가가 일탈 배치와 비교한다."""
# ponytail: 손실 유형 문자열 하나에 묶인다. 다른 제품·손실을 보게 되면 손실 유형을 설정으로 뺀다.


class BrStepLoss(Base):
    """공정별 손실 실적"""

    __tablename__ = "br_step_loss"
    __table_args__ = (
        PrimaryKeyConstraint("loss_seq", "step_no", "order_id", name="br_step_loss_pkey"),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="br_step_loss_step_no_fkey",
        ),
        CheckConstraint(
            "scope_type IN ('STEP_TOTAL', 'WINDOW', 'OUTSIDE_WINDOW')",
            name="scope_type",  # 규칙 적용 후 br_step_loss_scope_type_check
        ),
    )

    loss_seq: Mapped[int] = mapped_column(Integer, autoincrement=False, comment="손실 순번")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    loss_type: Mapped[str] = mapped_column(String(50), comment="손실 유형")
    loss_qty: Mapped[Decimal] = mapped_column(Numeric, comment="손실 수량")
    loss_unit: Mapped[str] = mapped_column(String(20), comment="손실 단위")
    scope_type: Mapped[str] = mapped_column(String(20), comment="집계 범위")
    elapsed_from_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="구간 시작(분)"
    )
    elapsed_to_min: Mapped[Decimal | None] = mapped_column(
        Numeric, nullable=True, comment="구간 종료(분)"
    )
    detection_point: Mapped[str | None] = mapped_column(
        String(50), nullable=True, comment="검출 위치"
    )
    source_ref: Mapped[str] = mapped_column(Text, comment="출처 참조")
