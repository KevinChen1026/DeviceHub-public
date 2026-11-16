"""Migrations are atomic (P1-5) and 0011 adds AUTOINCREMENT without losing a row (P1-4)."""

import importlib.util
import shutil

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.config import SERVER_DIR
from app.database import alembic_config, head_revision, make_engine, make_session_factory
from app.models import Base, Device


def _url(path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _upgrade(url: str, revision: str) -> None:
    command.upgrade(alembic_config(url), revision)


def _downgrade(url: str, revision: str) -> None:
    command.downgrade(alembic_config(url), revision)


# ---------- every migration is one transaction ----------

FAILING_REVISION = '''"""test only: adds a column and an index, then {what}

Revision ID: 9999
Revises: {down}
"""

import sqlalchemy as sa
from alembic import op

revision = "9999"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("half_done", sa.Integer))
    op.create_index("ix_half_done", "devices", ["half_done"])
    {fail}


def downgrade() -> None:
    op.drop_index("ix_half_done", table_name="devices")
    # A batch rebuild loses AUTOINCREMENT unless it is asked for again.
    with op.batch_alter_table("devices", table_kwargs={{"sqlite_autoincrement": True}}) as batch:
        batch.drop_column("half_done")
'''


def _scripts_with_extra_head(tmp_path, url: str, fail: bool) -> Config:
    scripts = tmp_path / "alembic"
    if not scripts.exists():
        shutil.copytree(
            SERVER_DIR / "alembic", scripts, ignore=shutil.ignore_patterns("__pycache__")
        )
    body = FAILING_REVISION.format(
        down=head_revision(),
        what="fails" if fail else "succeeds",
        fail='raise RuntimeError("power cut")' if fail else "pass",
    )
    (scripts / "versions" / "9999_test_only.py").write_text(body, encoding="utf-8")
    config = alembic_config(url)
    config.set_main_option("script_location", str(scripts))
    return config


def _schema(url: str) -> list[tuple]:
    engine = sa.create_engine(url)
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT type, name, sql FROM sqlite_master ORDER BY name"))
        got = [tuple(r) for r in rows]
        got.append(conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar())
    engine.dispose()
    return got


def test_a_migration_that_fails_halfway_leaves_no_trace(tmp_path):
    url = _url(tmp_path / "m.db")
    # Two revisions back: the ones before the failing one still land.
    _upgrade(url, "0009")
    config = _scripts_with_extra_head(tmp_path, url, fail=True)

    with pytest.raises(RuntimeError, match="power cut"):
        command.upgrade(config, "head")

    reference = _url(tmp_path / "head.db")
    _upgrade(reference, "head")
    # Schema and version are those of a database at the real head: the failed
    # revision's column and index went back with it.
    assert _schema(url) == _schema(reference)

    # Fixed and run again: no "duplicate column name".
    config = _scripts_with_extra_head(tmp_path, url, fail=False)
    command.upgrade(config, "head")
    engine = sa.create_engine(url)
    assert "half_done" in {c["name"] for c in sa.inspect(engine).get_columns("devices")}
    engine.dispose()
    # Batch mode (a table rebuild) works inside the transaction too.
    command.downgrade(config, "-1")
    assert _structure(url) == _structure(reference)


def test_every_revision_upgrades_and_downgrades_from_scratch(tmp_path):
    url = _url(tmp_path / "m.db")
    _upgrade(url, "head")
    _downgrade(url, "base")
    engine = sa.create_engine(url)
    assert set(sa.inspect(engine).get_table_names()) <= {"alembic_version", "sqlite_sequence"}
    engine.dispose()
    _upgrade(url, "head")

    # The head schema is the models' schema, AUTOINCREMENT included: a later
    # batch_alter_table on devices, api_tokens or tasks that forgets
    # table_kwargs={"sqlite_autoincrement": True} fails here.
    fresh = _url(tmp_path / "fresh.db")
    fresh_engine = sa.create_engine(fresh)
    Base.metadata.create_all(fresh_engine)
    fresh_engine.dispose()
    assert _structure(url) == _structure(fresh)


# ---------- 0011: AUTOINCREMENT without losing a row ----------

T = "2026-11-14 03:00:00.000000"


def _populate_0010(url: str) -> None:
    engine = sa.create_engine(url)
    device = sa.text(
        "INSERT INTO devices (id, name, device_type, network_location, wol_enabled, "
        "power_control, enabled, is_server, created_at, updated_at, lan_ip) "
        "VALUES (:id, :name, 'desktop', 'home', 0, 'none', 1, :srv, :t, :t, :ip)"
    )
    token = sa.text(
        "INSERT INTO api_tokens (id, token_type, device_id, name, token_hash, token_prefix, "
        "created_at) VALUES (:id, :type, :d, :n, :h, :p, :t)"
    )
    task = sa.text(
        "INSERT INTO tasks (id, device_id, action, params, source, requested_by, status, "
        "requested_at, parent_task_id) VALUES (:id, :d, 'wol', '{}', 'web', 'me', :s, :t, :p)"
    )
    with engine.begin() as conn:
        # Gaps on purpose: every id must come through as it is.
        conn.execute(
            device,
            [
                {"id": 1, "name": "PI", "srv": 1, "t": T, "ip": "192.168.0.2"},
                {"id": 2, "name": "DESKTOP", "srv": 0, "t": T, "ip": None},
                {"id": 5, "name": "LAPTOP", "srv": 0, "t": T, "ip": "10.0.0.5"},
            ],
        )
        for d in (1, 2, 5):
            conn.execute(
                sa.text(
                    "INSERT INTO device_status (device_id, overall_status, consecutive_failures) "
                    "VALUES (:d, 'online', 0)"
                ),
                {"d": d},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO metrics (device_id, collected_at, sample_count, cpu_percent, "
                    "extra) VALUES (:d, :t, 4, :c, :e)"
                ),
                [
                    {"d": d, "t": f"2026-11-14 03:0{m}:00", "c": 1.5 * m, "e": '{"disks": []}'}
                    for m in range(3)
                ],
            )
            conn.execute(
                sa.text(
                    "INSERT INTO metrics_rollup (device_id, bucket, bucket_start, metric_name, "
                    "avg_value, min_value, max_value, sample_count) "
                    "VALUES (:d, '5m', :t, 'cpu', 1, 0, 2, 12)"
                ),
                {"d": d, "t": T},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO status_history (device_id, from_status, to_status, reason, "
                    "changed_at) VALUES (:d, 'unknown', 'online', 'agent', :t)"
                ),
                {"d": d, "t": T},
            )
        conn.execute(
            token,
            [
                {"id": 3, "type": "agent", "d": 2, "n": "a", "h": "h3", "p": "dh_3", "t": T},
                {"id": 7, "type": "agent", "d": 5, "n": "b", "h": "h7", "p": "dh_7", "t": T},
                {"id": 8, "type": "service", "d": None, "n": "bot", "h": "h8", "p": "dh_8", "t": T},
            ],
        )
        conn.execute(
            task,
            [
                {"id": 4, "d": 2, "s": "failed", "t": T, "p": None},
                {"id": 9, "d": 2, "s": "succeeded", "t": T, "p": 4},
                {"id": 10, "d": 5, "s": "running", "t": T, "p": None},
            ],
        )
        conn.execute(
            sa.text(
                "INSERT INTO audit_log (occurred_at, actor, action, subject, detail) "
                "VALUES (:t, 'cli', 'device_added', 'PI', 'x')"
            ),
            {"t": T},
        )
        conn.execute(
            sa.text(
                "INSERT INTO backups (started_at, finished_at, trigger, requested_by, status, "
                "file_name, size_bytes, copy_status) "
                "VALUES (:t, :t, 'scheduled', 'scheduler', 'succeeded', 'f.db', 10, 'skipped')"
            ),
            {"t": T},
        )
    engine.dispose()


def _all_rows(url: str) -> dict[str, list[tuple]]:
    """Every row of every table, by rowid. Same columns in the same order compare whole."""
    engine = sa.create_engine(url)
    skip = {"sqlite_sequence", "alembic_version"}
    tables = [t for t in sa.inspect(engine).get_table_names() if t not in skip]
    with engine.connect() as conn:
        got = {
            t: [tuple(r) for r in conn.exec_driver_sql(f'SELECT * FROM "{t}" ORDER BY rowid')]
            for t in tables
        }
    engine.dispose()
    return got


def _structure(url: str) -> dict:
    engine = sa.create_engine(url)
    insp = sa.inspect(engine)
    with engine.connect() as conn:
        index_sql = dict(
            conn.execute(
                sa.text(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"
                )
            ).all()
        )
        table_sql = dict(
            conn.execute(sa.text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")).all()
        )
    got = {}
    for table in sorted(set(insp.get_table_names()) - {"alembic_version", "sqlite_sequence"}):
        got[table] = {
            "columns": sorted(
                (c["name"], c["nullable"], c["primary_key"]) for c in insp.get_columns(table)
            ),
            "pk": insp.get_pk_constraint(table)["constrained_columns"],
            "fks": sorted(
                (
                    tuple(f["constrained_columns"]),
                    f["referred_table"],
                    tuple(f["referred_columns"]),
                    f["options"].get("ondelete"),
                )
                for f in insp.get_foreign_keys(table)
            ),
            "unique": sorted(tuple(u["column_names"]) for u in insp.get_unique_constraints(table)),
            "indexes": sorted(
                (
                    i["name"],
                    tuple(i["column_names"]),
                    bool(i["unique"]),
                    # The partial index's WHERE clause.
                    " ".join(index_sql[i["name"]].split()).partition(" WHERE ")[2],
                )
                for i in insp.get_indexes(table)
            ),
            "autoincrement": "AUTOINCREMENT" in table_sql[table],
        }
    engine.dispose()
    return got


def _count(conn, query: str) -> int:
    return conn.execute(sa.text(query)).scalar()


def test_0011_keeps_every_row_and_id_and_never_reuses_an_id(tmp_path):
    url = _url(tmp_path / "m.db")
    _upgrade(url, "0010")
    _populate_0010(url)
    before = _all_rows(url)
    assert sum(len(rows) for rows in before.values()) > 25

    _upgrade(url, "0011")

    assert _all_rows(url) == before

    # Same structure as a database made from the models.
    fresh = _url(tmp_path / "fresh.db")
    fresh_engine = sa.create_engine(fresh)
    Base.metadata.create_all(fresh_engine)
    fresh_engine.dispose()
    migrated = _structure(url)
    assert migrated == _structure(fresh)
    with_autoincrement = [t for t, s in migrated.items() if s["autoincrement"]]
    assert with_autoincrement == ["api_tokens", "devices", "tasks"]
    engine = sa.create_engine(url)
    with engine.connect() as conn:
        # compare_type off: FLOAT vs Double on older columns is the same thing in SQLite.
        context = MigrationContext.configure(conn, opts={"compare_type": False})
        assert compare_metadata(context, Base.metadata) == []
        sequences = conn.exec_driver_sql("SELECT name, seq FROM sqlite_sequence ORDER BY name")
        assert sequences.all() == [("api_tokens", 8), ("devices", 5), ("tasks", 10)]
    engine.dispose()

    # The application's engine, foreign keys on.
    engine = make_engine(url)
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM devices WHERE id = 5"))
    with engine.connect() as conn:
        # Cascades still work after the rebuild.
        assert _count(conn, "SELECT count(*) FROM metrics WHERE device_id = 5") == 0
        assert _count(conn, "SELECT count(*) FROM api_tokens WHERE device_id = 5") == 0
        assert _count(conn, "SELECT count(*) FROM tasks WHERE device_id = 5") == 0
        assert _count(conn, "SELECT count(*) FROM metrics") == 6
        assert _count(conn, "SELECT count(*) FROM tasks WHERE parent_task_id = 4") == 1
    with make_session_factory(engine).begin() as session:
        device = Device(name="NEW", device_type="laptop", network_location="remote")
        session.add(device)
        session.flush()
        # Not 5 again, although 5 is gone and 2 is the highest id left.
        assert device.id == 6
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO metrics (device_id, collected_at, sample_count) VALUES (99, :t, 1)"
            ),
            {"t": T},
        )
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(sa.text("UPDATE devices SET is_server = 1 WHERE id = 2"))
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
        conn.execute(sa.text("UPDATE devices SET name = 'PI' WHERE id = 2"))
    engine.dispose()


def test_0011_downgrades_without_losing_a_row(tmp_path):
    url = _url(tmp_path / "m.db")
    _upgrade(url, "0010")
    _populate_0010(url)
    before = _all_rows(url)
    at_0010 = _structure(url)

    _upgrade(url, "0011")
    _downgrade(url, "0010")

    assert _all_rows(url) == before
    assert _structure(url) == at_0010
    _upgrade(url, "0011")
    assert _all_rows(url) == before


def _load_0011():
    path = SERVER_DIR / "alembic" / "versions" / "0011_autoincrement_ids.py"
    spec = importlib.util.spec_from_file_location("migration_0011_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0011_refuses_to_run_with_foreign_keys_on(tmp_path):
    """The guard that keeps DROP TABLE devices from cascading into every child table."""
    url = _url(tmp_path / "m.db")
    _upgrade(url, "0010")
    _populate_0010(url)
    before = _all_rows(url)
    engine = sa.create_engine(url)

    @sa.event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    with engine.connect() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            with pytest.raises(RuntimeError, match="foreign keys off"):
                _load_0011().upgrade()
        conn.rollback()
    engine.dispose()
    assert _all_rows(url) == before
