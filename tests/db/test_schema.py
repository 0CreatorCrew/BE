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


def _migration_sql(name: str) -> str:
    """ALTER 스크립트. psql 메타 명령(`\\set` 등)은 서버가 모르는 문법이라 뺀다."""
    from tests.db.conftest import SCHEMA_SQL

    lines = (SCHEMA_SQL.parent / "alter" / name).read_text().splitlines()
    return "\n".join(line for line in lines if not line.startswith("\\"))


def test_user_session_migration_preserves_existing_rows(postgres_url: URL) -> None:
    import psycopg

    # 임시 테이블이 public의 동명 테이블보다 먼저 해석된다. 실제 적용 SQL을 그대로 실행한다.
    with psycopg.connect(
        **postgres_url.translate_connect_args(username="user", database="dbname"), autocommit=True
    ) as conn:
        conn.execute("CREATE TEMP TABLE people (person_id integer PRIMARY KEY)")
        conn.execute("CREATE TEMP TABLE chat_thread (user_id varchar(100))")
        conn.execute("INSERT INTO people VALUES (1), (2)")
        conn.execute("INSERT INTO chat_thread VALUES ('1')")
        conn.execute(_migration_sql("2026-12-04_user_session.sql"))
        assert (
            conn.execute("SELECT login_id, pwd_hash FROM people").fetchall() == [(None, None)] * 2
        )
        assert conn.execute("SELECT user_id, owner_person_id FROM chat_thread").fetchone() == (
            "1",
            None,
        )
        conn.execute("UPDATE people SET login_id = 'test' WHERE person_id = 1")
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("UPDATE people SET login_id = 'test' WHERE person_id = 2")


def test_people_department_migration_can_run_twice(postgres_url: URL) -> None:
    import psycopg

    with psycopg.connect(
        **postgres_url.translate_connect_args(username="user", database="dbname"), autocommit=True
    ) as conn:
        conn.execute("CREATE TEMP TABLE people (person_id integer PRIMARY KEY)")
        conn.execute("INSERT INTO people VALUES (1)")
        sql = _migration_sql("2026-12-07_people_department.sql")
        conn.execute(sql)
        assert conn.execute("SELECT department FROM people").fetchall() == [(None,)]
        conn.execute("UPDATE people SET department = '품질보증팀'")
        conn.execute(sql)
        assert conn.execute("SELECT department FROM people").fetchall() == [("품질보증팀",)]
