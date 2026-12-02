"""제품표준서와 표준서별 원료·공정·장비·IPC 기준."""

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    Date,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ProductStandard(Base):
    """제품 표준서"""

    __tablename__ = "product_standard"
    __table_args__ = (
        PrimaryKeyConstraint("ps_id", name="product_standard_pkey"),
        ForeignKeyConstraint(
            ["product_id"], ["product.product_id"], name="product_standard_product_id_fkey"
        ),
    )

    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    product_id: Mapped[int] = mapped_column(Integer, comment="제품 ID")
    indications: Mapped[str] = mapped_column(Text, comment="효능·효과")
    dosage_admin: Mapped[str] = mapped_column(Text, comment="용법·용량")
    standard_batch_size: Mapped[Decimal] = mapped_column(Numeric, comment="배치 당 제조 수량")
    batch_size_unit: Mapped[str] = mapped_column(
        String(20), comment="제조 수량의 실단위 (e.g. 만 정)"
    )
    written_date: Mapped[date] = mapped_column(Date, comment="작성일자")


class PsFormula(Base):
    """제품표준서별 원료 투입 기준량"""

    __tablename__ = "ps_formula"
    __table_args__ = (
        PrimaryKeyConstraint("ps_id", "material_id", name="ps_formula_pkey"),
        ForeignKeyConstraint(["ps_id"], ["product_standard.ps_id"], name="ps_formula_ps_id_fkey"),
        ForeignKeyConstraint(
            ["material_id"], ["material.material_id"], name="ps_formula_material_id_fkey"
        ),
    )

    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")
    qty_per_unit: Mapped[Decimal] = mapped_column(Numeric, comment="정당 원료 허가 분량")
    qty_unit: Mapped[str] = mapped_column(String(20), comment="원료 투입 분량 실단위 (e.g. mg)")


class PsProcessStep(Base):
    """제품표준서별 공정 기준"""

    __tablename__ = "ps_process_step"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "ps_id", name="ps_process_step_pkey"),
        ForeignKeyConstraint(
            ["ps_id"], ["product_standard.ps_id"], name="ps_process_step_ps_id_fkey"
        ),
        ForeignKeyConstraint(
            ["process_id"], ["process.process_id"], name="ps_process_step_process_id_fkey"
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="제품표준서 공정별 ID")
    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    theoretical_output: Mapped[Decimal] = mapped_column(Numeric, comment="공정별 이론 생산량")
    output_unit: Mapped[str] = mapped_column(String(20), comment="이론 생산량 단위")
    yield_lower_limit: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), comment="공정별 수율 하한 기준(%)"
    )
    process_id: Mapped[int] = mapped_column(Integer, comment="공정 ID")
    yield_upper_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(5, 2), nullable=True, comment="공정별 수율 상한 기준(%)"
    )


class PsStepEquipment(Base):
    """제품표준서별 공정 사용 장비"""

    __tablename__ = "ps_step_equipment"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "ps_id", "equipment_id", name="ps_step_equipment_pkey"),
        ForeignKeyConstraint(
            ["step_no", "ps_id"],
            ["ps_process_step.step_no", "ps_process_step.ps_id"],
            name="ps_step_equipment_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["equipment_id"], ["equipment.equipment_id"], name="ps_step_equipment_equipment_id_fkey"
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="제품표준서 공정별 ID")
    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    equipment_id: Mapped[int] = mapped_column(Integer, comment="장비 ID")


class PsIpcSpec(Base):
    """제품표준서별 공정 IPC 기준"""

    __tablename__ = "ps_ipc_spec"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "ps_id", "ipc_item_id", name="ps_ipc_spec_pkey"),
        ForeignKeyConstraint(
            ["step_no", "ps_id"],
            ["ps_process_step.step_no", "ps_process_step.ps_id"],
            name="ps_ipc_spec_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["ipc_item_id"], ["ipc_item.ipc_item_id"], name="ps_ipc_spec_ipc_item_id_fkey"
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    ipc_item_id: Mapped[int] = mapped_column(Integer, comment="IPC 항목 ID")
    lower_limit: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True, comment="하한")
    upper_limit: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True, comment="상한")
