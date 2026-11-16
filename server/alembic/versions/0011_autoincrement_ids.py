"""devices, api_tokens, tasks: AUTOINCREMENT, so an id is never handed out twice

Without it SQLite gives a new row max(id) + 1: delete the newest device and the
next one added gets its id, and anything still holding the old id (in memory,
in a browser tab, in an agent's log) now points at the new device.

SQLite can only add AUTOINCREMENT by rebuilding the table. This follows the
procedure in https://www.sqlite.org/lang_altertable.html#otheralter:
foreign keys off (alembic/env.py does that before the transaction starts;
with them on, dropping the old `devices` would cascade-delete every metric,
token, task and status row), create the new table under a temporary name,
copy every row with its id, drop the old table, rename the new one, recreate
the indexes, then `PRAGMA foreign_key_check` before the transaction commits.

The new tables are made from each table's own CREATE TABLE text, changed only
where the primary key is declared, so columns, defaults and constraints stay
exactly as they are. Anything unexpected raises, and the whole revision rolls
back.

`sqlite_sequence` starts at the highest id in each table. Ids deleted before
this revision ran (above the highest remaining one) cannot be known and may
be used once more; from here on none is.

Downgrade rebuilds the tables the same way without AUTOINCREMENT.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-16
"""

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Parents first. Order does not matter with foreign keys off, but it reads right.
TABLES = ("devices", "api_tokens", "tasks")

_HEADER = re.compile(r'^CREATE TABLE "?(\w+)"? \(')
_PLAIN_ID = re.compile(r"\bid INTEGER NOT NULL,")
_TABLE_PK = re.compile(r"\bPRIMARY KEY \(id\),\s*")
_INLINE_ID = re.compile(r"\bid INTEGER NOT NULL PRIMARY KEY,")
_AUTO_ID = re.compile(r"\bid INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,")
_AUTO = "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,"


def _one(conn, query: str, **params):
    return conn.execute(sa.text(query), params).scalar_one_or_none()


def _replace_once(pattern: re.Pattern, replacement: str, sql: str, table: str) -> str:
    new, count = pattern.subn(replacement, sql)
    if count != 1:
        raise RuntimeError(
            f"0011: unexpected CREATE TABLE for {table} ({pattern.pattern!r} found {count} "
            f"times), nothing changed:\n{sql}"
        )
    return new


def _with_autoincrement(sql: str, table: str) -> str:
    if _INLINE_ID.search(sql):
        # As this revision's downgrade leaves it.
        return _replace_once(_INLINE_ID, _AUTO, sql, table)
    sql = _replace_once(_PLAIN_ID, _AUTO, sql, table)
    return _replace_once(_TABLE_PK, "", sql, table)


def _without_autoincrement(sql: str, table: str) -> str:
    return _replace_once(_AUTO_ID, "id INTEGER NOT NULL PRIMARY KEY,", sql, table)


def _fk_problems(conn) -> set[tuple]:
    # (table, rowid, parent): fkid is left out, it follows constraint order.
    return {tuple(row[:3]) for row in conn.exec_driver_sql("PRAGMA foreign_key_check")}


def _rebuild(conn, table: str, change) -> None:
    sql = _one(conn, "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t", t=table)
    if sql is None or not _HEADER.match(sql) or _HEADER.match(sql).group(1) != table:
        raise RuntimeError(f"0011: table {table} not found or not as expected, nothing changed")
    temp = f"_new_{table}"
    new_sql = _HEADER.sub(f"CREATE TABLE {temp} (", change(sql, table), count=1)
    # Explicit indexes; the ones SQLite makes for UNIQUE come back with the table.
    indexes = [
        row[0]
        for row in conn.execute(
            sa.text(
                "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = :t "
                "AND sql IS NOT NULL ORDER BY name"
            ),
            {"t": table},
        )
    ]
    columns = ", ".join(
        f'"{row[1]}"' for row in conn.exec_driver_sql(f'PRAGMA table_info("{table}")')
    )
    rows = _one(conn, f'SELECT count(*) FROM "{table}"')

    conn.exec_driver_sql(new_sql)
    conn.exec_driver_sql(f'INSERT INTO {temp} ({columns}) SELECT {columns} FROM "{table}"')
    conn.exec_driver_sql(f'DROP TABLE "{table}"')
    conn.exec_driver_sql(f'ALTER TABLE {temp} RENAME TO "{table}"')
    for index_sql in indexes:
        conn.exec_driver_sql(index_sql)

    if _one(conn, f'SELECT count(*) FROM "{table}"') != rows:
        raise RuntimeError(f"0011: {table} lost rows while being rebuilt, nothing changed")


def _seed_sequences(conn) -> None:
    for table in TABLES:
        conn.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = :t"), {"t": table})
        conn.execute(
            sa.text(
                f'INSERT INTO sqlite_sequence (name, seq) SELECT :t, max(id) FROM "{table}" '
                "HAVING max(id) IS NOT NULL"
            ),
            {"t": table},
        )


def _run(change, seed: bool) -> None:
    conn = op.get_bind()
    if conn.exec_driver_sql("PRAGMA foreign_keys").scalar() != 0:
        # Dropping a parent table would delete every child row with it.
        raise RuntimeError("0011 must run with foreign keys off (see alembic/env.py)")
    before = _fk_problems(conn)
    for table in TABLES:
        _rebuild(conn, table, change)
    if seed:
        _seed_sequences(conn)
    after = _fk_problems(conn)
    if after - before:
        raise RuntimeError(
            f"0011: foreign keys broken by the rebuild, nothing changed: {sorted(after - before)}"
        )


def upgrade() -> None:
    _run(_with_autoincrement, seed=True)


def downgrade() -> None:
    # Dropping an AUTOINCREMENT table also drops its sqlite_sequence row.
    _run(_without_autoincrement, seed=False)
