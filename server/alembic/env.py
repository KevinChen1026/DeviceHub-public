"""Alembic environment.

The database URL comes from the caller (`run_migrations`) or, when alembic is
invoked from the command line, from the server settings.

Every migration runs in its own transaction, version bump included: one that
fails halfway (an error, a power cut) leaves no trace, and the next start
retries it from the same place. pysqlite does not do this on its own: it
commits before every DDL statement. So its transaction handling is switched
off and BEGIN is sent explicitly (the SQLAlchemy recipe for transactional DDL
on pysqlite).

Foreign keys are off on the migration connection, as SQLite asks for any
table rebuild: with them on, dropping the old copy of a parent table would
cascade-delete every child row. `PRAGMA foreign_keys` cannot change inside a
transaction, so it is set when the connection opens. A migration that
rebuilds a table runs `PRAGMA foreign_key_check` itself before it commits.

devices, api_tokens and tasks use AUTOINCREMENT (0011). A batch_alter_table
that rebuilds one of them drops it unless it passes
`table_kwargs={"sqlite_autoincrement": True}`; tests/test_migration_safety.py
compares the head schema with the models and catches that.
"""

from alembic import context
from sqlalchemy import create_engine, event, pool

from app.config import Settings
from app.models import Base

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    return config.get_main_option("sqlalchemy.url") or Settings().database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        render_as_batch=True,
        transactional_ddl=True,
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(_database_url(), poolclass=pool.NullPool)

    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection, _record) -> None:
        # No implicit BEGIN / COMMIT from pysqlite: SQLAlchemy's begin() below
        # starts every transaction, DDL included.
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("PRAGMA foreign_keys=OFF")

    @event.listens_for(engine, "begin")
    def _begin(connection) -> None:
        # IMMEDIATE: take the write lock up front rather than fail halfway.
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    with engine.connect() as connection:
        # render_as_batch: SQLite cannot ALTER most things in place.
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=True,
            transactional_ddl=True,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
