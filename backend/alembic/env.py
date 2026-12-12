"""Alembic environment.

Reads ``DATABASE_URL`` from the backend ``.env`` (through
``app.config`` — the same source the application uses, so migrations
always run against the right Neon database) and points Alembic at the
ORM metadata in ``app.models`` so ``--autogenerate`` works.

SSL: the URL is normalized through ``app.database._to_psycopg_url`` so
``postgresql://`` from the Neon console becomes the Psycopg 3 dialect
with ``sslmode=require``.
"""

import logging
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# Make the ``app`` package importable when alembic runs from backend/.
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import DATABASE_URL  # noqa: E402
from app.database import Base, _to_psycopg_url  # noqa: E402
from app import models  # noqa: F401,E402 — import registers all tables

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy backend/.env.example to "
            "backend/.env and paste your Neon connection string."
        )
    return _to_psycopg_url(DATABASE_URL)


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting (--sql mode)."""
    url = _database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to Neon and apply migrations."""
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
