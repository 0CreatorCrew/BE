"""IPC·완제품·원료 로트 시험 항목과 결과."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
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


class IpcItem(Base):
    """IPC 항목"""

    __tablename__ = "ipc_item"
    __table_args__ = (
        PrimaryKeyConstraint("ipc_item_id", name="ipc_item_pkey"),
        ForeignKeyConstraint(
            ["process_id"], ["process.process_id"], name="ipc_item_process_id_fkey"
        ),
        UniqueConstraint("item_code", name="ipc_item_item_code_key"),
    )

    ipc_item_id: Mapped[int] = mapped_column(Integer, comment="IPC 항목 ID")
    item_name: Mapped[str] = mapped_column(String(100), comment="항목명")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="단위")
    process_id: Mapped[int] = mapped_column(Integer, comment="공정 ID")
    item_code: Mapped[str] = mapped_column(String(50), comment="항목 코드")


class BrIpcResult(Base):
    """제조기록서별 IPC 결과"""

    __tablename__ = "br_ipc_result"
    __table_args__ = (
        PrimaryKeyConstraint(
            "test_seq", "step_no", "order_id", "ipc_item_id", name="br_ipc_result_pkey"
        ),
        ForeignKeyConstraint(
            ["step_no", "order_id"],
            ["br_step.step_no", "br_step.order_id"],
            name="br_ipc_result_step_no_fkey",
        ),
        ForeignKeyConstraint(
            ["ipc_item_id"], ["ipc_item.ipc_item_id"], name="br_ipc_result_ipc_item_id_fkey"
        ),
        ForeignKeyConstraint(
            ["tester_id"], ["people.person_id"], name="br_ipc_result_tester_id_fkey"
        ),
    )

    test_seq: Mapped[int] = mapped_column(Integer, comment="측정 차수")
    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    ipc_item_id: Mapped[int] = mapped_column(Integer, comment="IPC 항목 ID")
    spec: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="판정 기준")
    measured_value: Mapped[Decimal | None] = mapped_column(Numeric, nullable=True, comment="측정값")
    result_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="측정 결과(서술)")
    judgement: Mapped[str | None] = mapped_column(String(10), nullable=True, comment="판정")
    tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="측정 일시")
    tester_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="시험자 ID")


class FpTestItem(Base):
    """완제품 시험 항목"""

    __tablename__ = "fp_test_item"
    __table_args__ = (
        PrimaryKeyConstraint("fp_item_id", name="fp_test_item_pkey"),
        UniqueConstraint("item_code", name="fp_test_item_item_code_key"),
    )

    fp_item_id: Mapped[int] = mapped_column(Integer, comment="완제품 시험 항목 ID")
    item_code: Mapped[str] = mapped_column(String(50), comment="항목 코드")
    item_name: Mapped[str] = mapped_column(String(50), comment="항목명")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="단위")


class BrFpResult(Base):
    """제조기록서별 완제품 시험 결과"""

    __tablename__ = "br_fp_result"
    __table_args__ = (
        PrimaryKeyConstraint("test_seq", "order_id", "fp_item_id", name="br_fp_result_pkey"),
        ForeignKeyConstraint(
            ["order_id"], ["manufacturing_order.order_id"], name="br_fp_result_order_id_fkey"
        ),
        ForeignKeyConstraint(
            ["fp_item_id"], ["fp_test_item.fp_item_id"], name="br_fp_result_fp_item_id_fkey"
        ),
        ForeignKeyConstraint(
            ["tester_id"], ["people.person_id"], name="br_fp_result_tester_id_fkey"
        ),
    )

    test_seq: Mapped[int] = mapped_column(Integer, comment="시험 회차")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조지시서 ID")
    fp_item_id: Mapped[int] = mapped_column(Integer, comment="완제품 시험 항목 ID")
    spec: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="규격")
    measured_value: Mapped[Decimal] = mapped_column(Numeric(12, 4), comment="측정값")
    judgement: Mapped[str | None] = mapped_column(String(10), nullable=True, comment="판정")
    tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="시험 일시")
    tester_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="시험자 ID")


class MaterialLot(Base):
    """원료 로트"""

    __tablename__ = "material_lot"
    __table_args__ = (
        PrimaryKeyConstraint("material_lot_no", "material_id", name="material_lot_pkey"),
        ForeignKeyConstraint(
            ["material_id"], ["material.material_id"], name="material_lot_material_id_fkey"
        ),
    )

    material_lot_no: Mapped[str] = mapped_column(String(50), comment="원료 로트 번호")
    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")


class MaterialTestItem(Base):
    """원료 시험 항목"""

    __tablename__ = "material_test_item"
    __table_args__ = (
        PrimaryKeyConstraint("mt_item_id", name="material_test_item_pkey"),
        UniqueConstraint("item_code", name="material_test_item_item_code_key"),
    )

    mt_item_id: Mapped[int] = mapped_column(Integer, comment="원료 시험 항목 ID")
    item_code: Mapped[str] = mapped_column(String(50), comment="항목 코드")
    item_name: Mapped[str] = mapped_column(String(50), comment="항목명")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="단위")


class MaterialLotTestResult(Base):
    """원료 로트별 시험 결과"""

    __tablename__ = "material_lot_test_result"
    __table_args__ = (
        PrimaryKeyConstraint(
            "test_seq",
            "mt_item_id",
            "material_lot_no",
            "material_id",
            name="material_lot_test_result_pkey",
        ),
        ForeignKeyConstraint(
            ["mt_item_id"],
            ["material_test_item.mt_item_id"],
            name="material_lot_test_result_mt_item_id_fkey",
        ),
        ForeignKeyConstraint(
            ["material_lot_no", "material_id"],
            ["material_lot.material_lot_no", "material_lot.material_id"],
            name="material_lot_test_result_material_lot_no_fkey",
        ),
        ForeignKeyConstraint(
            ["tester_id"], ["people.person_id"], name="material_lot_test_result_tester_id_fkey"
        ),
    )

    test_seq: Mapped[int] = mapped_column(Integer, comment="시험 회차")
    mt_item_id: Mapped[int] = mapped_column(Integer, comment="원료 시험 항목 ID")
    material_lot_no: Mapped[str] = mapped_column(String(50), comment="원료 로트 번호")
    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")
    spec: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="규격")
    measured_value: Mapped[Decimal] = mapped_column(Numeric(12, 4), comment="측정값")
    judgement: Mapped[str | None] = mapped_column(String(10), nullable=True, comment="판정")
    tested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="시험 일시")
    tester_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="시험자 ID")
