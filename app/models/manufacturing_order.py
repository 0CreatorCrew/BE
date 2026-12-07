"""제조지시서와 지시서별 원료·공정 기준."""

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ManufacturingOrder(Base):
    """제조지시서"""

    __tablename__ = "manufacturing_order"
    __table_args__ = (
        PrimaryKeyConstraint("order_id", name="manufacturing_order_pkey"),
        ForeignKeyConstraint(
            ["ps_id"], ["product_standard.ps_id"], name="manufacturing_order_ps_id_fkey"
        ),
        ForeignKeyConstraint(
            ["instructor_id"], ["people.person_id"], name="manufacturing_order_instructor_id_fkey"
        ),
        ForeignKeyConstraint(
            ["campaign_id"], ["campaign.campaign_id"], name="manufacturing_order_campaign_id_fkey"
        ),
        ForeignKeyConstraint(
            ["engineer_id"], ["people.person_id"], name="manufacturing_order_engineer_id_fkey"
        ),
        ForeignKeyConstraint(
            ["qa_id"], ["people.person_id"], name="manufacturing_order_qa_id_fkey"
        ),
        UniqueConstraint("batch_no", name="manufacturing_order_batch_no_key"),
        CheckConstraint(
            "source_type IN ('lek', 'synthetic')",
            name="source_type",  # 규칙 적용 후 manufacturing_order_source_type_check
        ),
    )

    order_id: Mapped[int] = mapped_column(Integer, comment="제조지시서 ID")
    ps_id: Mapped[int] = mapped_column(Integer, comment="제품표준서 ID")
    instructor_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="제조지시자 ID"
    )
    batch_no: Mapped[str] = mapped_column(String(50), comment="제조 번호")
    batch_size: Mapped[Decimal] = mapped_column(Numeric, comment="배치 당 제조 수량")
    batch_size_unit: Mapped[str] = mapped_column(
        String(20), comment="제조 수량의 실단위 (e.g. 만 정)"
    )
    instructed_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="제조지시일자"
    )
    campaign_id: Mapped[int] = mapped_column(Integer, comment="캠페인 ID")
    source_type: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="데이터 출처"
    )
    engineer_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="담당 공정 엔지니어 ID"
    )
    qa_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="담당 품질 담당자 ID")


class MoMaterial(Base):
    """제조 지시서별 원료 기준량"""

    __tablename__ = "mo_material"
    __table_args__ = (
        PrimaryKeyConstraint("order_id", "material_id", name="mo_material_pkey"),
        ForeignKeyConstraint(
            ["order_id"], ["manufacturing_order.order_id"], name="mo_material_order_id_fkey"
        ),
        ForeignKeyConstraint(
            ["material_id"], ["material.material_id"], name="mo_material_material_id_fkey"
        ),
    )

    order_id: Mapped[int] = mapped_column(Integer, comment="제조지시서 ID")
    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")
    qty_per_batch: Mapped[Decimal] = mapped_column(Numeric, comment="배치당 원료 허가 분량")
    qty_unit: Mapped[str] = mapped_column(String(20), comment="원료 투입 분량 실단위(e.g. mg)")


class MoStep(Base):
    """제조지시서별 공정 기준"""

    __tablename__ = "mo_step"
    __table_args__ = (
        PrimaryKeyConstraint("step_no", "order_id", name="mo_step_pkey"),
        ForeignKeyConstraint(
            ["order_id"], ["manufacturing_order.order_id"], name="mo_step_order_id_fkey"
        ),
        ForeignKeyConstraint(
            ["process_id"], ["process.process_id"], name="mo_step_process_id_fkey"
        ),
    )

    step_no: Mapped[int] = mapped_column(Integer, comment="공정 순서")
    order_id: Mapped[int] = mapped_column(Integer, comment="제조 ID")
    yield_lower_limit: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), comment="공정별 수율 하한 기준(%)"
    )
    process_id: Mapped[int] = mapped_column(Integer, comment="공정 ID")
    yield_upper_limit: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 3), nullable=True, comment="공정별 수율 상한 기준(%)"
    )
