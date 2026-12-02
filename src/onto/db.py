"""Postgres 연결과 표 만들기. (뼈대: Claude)"""

from pathlib import Path

import psycopg
from psycopg.rows import dict_row

SCHEMA = Path(__file__).resolve().parents[2] / "sql" / "schema.sql"


def connect(dsn: str) -> psycopg.Connection:
    """dsn 예: postgresql://onto:onto@localhost:5432/onto. 행은 dict로 돌려준다."""
    return psycopg.connect(dsn, row_factory=dict_row)


def apply_schema(conn: psycopg.Connection) -> None:
    """sql/schema.sql을 실행한다. 여러 번 실행해도 안전하게(IF NOT EXISTS) 쓰는 건 schema.sql의 몫."""
    conn.execute(SCHEMA.read_text(encoding="utf-8"))
    conn.commit()
