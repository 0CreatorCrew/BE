"""data/schema.sql(정본)과 ORM 모델(app/models)이 일치하는지 검증한다."""

import pytest
from sqlalchemy import URL, Table, create_engine, inspect
from sqlalchemy.dialects import postgresql

import app.models  # noqa: F401  (모든 모델을 Base.metadata에 등록)
from app.db import Base

DIALECT = postgresql.dialect()


@pytest.fixture(scope="module")
def inspector(postgres_url: URL):
    engine = create_engine(postgres_url)
    yield inspect(engine)
    engine.dispose()


def _orm_tables() -> dict[str, Table]:
    return dict(Base.metadata.tables)


def test_same_tables(inspector) -> None:
    assert set(inspector.get_table_names()) == set(_orm_tables())
    assert len(_orm_tables()) == 48


@pytest.mark.parametrize("table_name", sorted(_orm_tables()))
def test_table_matches_orm(inspector, table_name: str) -> None:
    table = _orm_tables()[table_name]

    db_columns = [
        (c["name"], c["type"].compile(dialect=DIALECT), c["nullable"])
        for c in inspector.get_columns(table_name)
    ]
    orm_columns = [(c.name, c.type.compile(dialect=DIALECT), c.nullable) for c in table.columns]
    assert db_columns == orm_columns

    db_pk = inspector.get_pk_constraint(table_name)
    assert (db_pk["name"], db_pk["constrained_columns"]) == (
        table.primary_key.name,
        [c.name for c in table.primary_key.columns],
    )

    db_fks = {
        (
            fk["name"],
            tuple(fk["constrained_columns"]),
            fk["referred_table"],
            tuple(fk["referred_columns"]),
        )
        for fk in inspector.get_foreign_keys(table_name)
    }
    orm_fks = {
        (
            fk.name,
            tuple(fk.column_keys),
            fk.referred_table.name,
            tuple(e.column.name for e in fk.elements),
        )
        for fk in table.foreign_key_constraints
    }
    assert db_fks == orm_fks

    db_uniques = {
        (u["name"], tuple(u["column_names"])) for u in inspector.get_unique_constraints(table_name)
    }
    orm_uniques = {
        (u.name, tuple(c.name for c in u.columns))
        for u in table.constraints
        if u.__class__.__name__ == "UniqueConstraint"
    }
    assert db_uniques == orm_uniques

    db_checks = {c["name"] for c in inspector.get_check_constraints(table_name)}
    orm_checks = {c.name for c in table.constraints if c.__class__.__name__ == "CheckConstraint"}
    assert db_checks == orm_checks

    db_indexes = {
        (i["name"], tuple(i["column_names"]), bool(i["unique"]))
        for i in inspector.get_indexes(table_name)
        if "duplicates_constraint" not in i  # UNIQUE 제약의 인덱스는 위에서 비교
    }
    orm_indexes = {
        (i.name, tuple(c.name for c in i.columns), bool(i.unique)) for i in table.indexes
    }
    assert db_indexes == orm_indexes
