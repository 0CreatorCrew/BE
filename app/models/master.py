"""기준정보: 제품, 원료, 장비, 공정, 공정 운전 인자, 사람, 캠페인."""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

CAMPAIGN_ACTIVE = "운영 중"
CAMPAIGN_CLOSED = "종료"


class Product(Base):
    """제품 정보"""

    __tablename__ = "product"
    __table_args__ = (
        PrimaryKeyConstraint("product_id", name="product_pkey"),
        UniqueConstraint("product_code", name="product_product_code_key"),
    )

    product_id: Mapped[int] = mapped_column(Integer, comment="제품 ID")
    product_name: Mapped[str] = mapped_column(String(200), comment="제품명")
    dosage_form: Mapped[str] = mapped_column(String(50), comment="제형")
    description: Mapped[str] = mapped_column(Text, comment="성상")
    product_code: Mapped[str] = mapped_column(String(20), comment="제품 코드")


class Material(Base):
    """원료 정보"""

    __tablename__ = "material"
    __table_args__ = (PrimaryKeyConstraint("material_id", name="material_pkey"),)

    material_id: Mapped[int] = mapped_column(Integer, comment="원료 ID")
    material_name: Mapped[str] = mapped_column(String(200), comment="원료명")
    is_active_ingredient: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), comment="주성분 여부"
    )


class Equipment(Base):
    """장비"""

    __tablename__ = "equipment"
    __table_args__ = (PrimaryKeyConstraint("equipment_id", name="equipment_pkey"),)

    equipment_id: Mapped[int] = mapped_column(Integer, comment="장비 ID")
    equipment_name: Mapped[str] = mapped_column(String(200), comment="장비명")


class Process(Base):
    """공정"""

    __tablename__ = "process"
    __table_args__ = (PrimaryKeyConstraint("process_id", name="process_pkey"),)

    process_id: Mapped[int] = mapped_column(Integer, autoincrement=False, comment="공정 ID")
    process_name: Mapped[str] = mapped_column(String(100), comment="공정명")


class ProcessParam(Base):
    """공정 운전 인자 항목"""

    __tablename__ = "process_param"
    __table_args__ = (
        PrimaryKeyConstraint("param_id", name="process_param_pkey"),
        ForeignKeyConstraint(
            ["process_id"], ["process.process_id"], name="process_param_process_id_fkey"
        ),
        UniqueConstraint("param_code", name="process_param_param_code_key"),
    )

    param_id: Mapped[int] = mapped_column(Integer, comment="운전 인자 ID")
    param_code: Mapped[str] = mapped_column(String(50), comment="인자 코드")
    param_name: Mapped[str] = mapped_column(String(100), comment="인자명")
    unit: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="단위")
    process_id: Mapped[int] = mapped_column(Integer, comment="공정 ID")


class People(Base):
    """사람"""

    __tablename__ = "people"
    __table_args__ = (
        PrimaryKeyConstraint("person_id", name="people_pkey"),
        UniqueConstraint("login_id"),
        CheckConstraint("role IN ('공정 엔지니어', '품질 담당자')", name="role"),
    )

    person_id: Mapped[int] = mapped_column(Integer, autoincrement=False, comment="사람 ID")
    role: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="역할")
    person_name: Mapped[str | None] = mapped_column(String(20), nullable=True, comment="사람 이름")
    login_id: Mapped[str | None] = mapped_column(String(100), comment="로그인 ID")
    pwd_hash: Mapped[str | None] = mapped_column(Text, comment="비밀번호 해시 (Argon2id)")
    department: Mapped[str | None] = mapped_column(String(50), nullable=True, comment="부서")


class Campaign(Base):
    """캠페인"""

    __tablename__ = "campaign"
    __table_args__ = (
        PrimaryKeyConstraint("campaign_id", name="campaign_pkey"),
        UniqueConstraint("campaign_no", name="campaign_campaign_no_key"),
        CheckConstraint(
            f"status IN ('{CAMPAIGN_ACTIVE}', '{CAMPAIGN_CLOSED}')",
            name="status",  # 규칙 적용 후 campaign_status_check
        ),
    )

    campaign_id: Mapped[int] = mapped_column(Integer, comment="캠페인 ID")
    campaign_no: Mapped[str] = mapped_column(String(50), comment="캠페인 번호")
    status: Mapped[str] = mapped_column(
        String(10), server_default=text(f"'{CAMPAIGN_ACTIVE}'"), comment="운영 상태"
    )
