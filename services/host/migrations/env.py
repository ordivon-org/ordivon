from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import create_engine, pool

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def _database_target() -> tuple[str, dict[str, str]]:
    explicit = os.environ.get("ORDIVON_HOST_V2_SQLALCHEMY_URL")
    if explicit:
        return explicit, {}
    dsn = os.environ.get("ORDIVON_HOST_V2_DSN")
    if not dsn:
        raise RuntimeError("set ORDIVON_HOST_V2_DSN (or ORDIVON_HOST_V2_SQLALCHEMY_URL)")
    if dsn.startswith("postgresql://"):
        return "postgresql+psycopg://" + dsn.removeprefix("postgresql://"), {}
    if dsn.startswith("postgresql+"):
        return dsn, {}
    # A libpq keyword DSN is a valid Host connection input, not a SQLAlchemy URL.
    # Let libpq parse quoting and service options; keep credentials out of the URL.
    options = conninfo_to_dict(dsn)
    if not options:
        raise RuntimeError("ORDIVON_HOST_V2_DSN must identify a native connection")
    return "postgresql+psycopg://", options


def run_migrations_offline() -> None:
    url, _ = _database_target()
    context.configure(url=url, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url, connect_args = _database_target()
    engine = create_engine(url, connect_args=connect_args, poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
