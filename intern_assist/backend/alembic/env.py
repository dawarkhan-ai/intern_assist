"""Alembic environment.

Reads ``DATABASE_URL`` from the backend ``.env`` (through
``app.core.config`` — the same source the application uses, so
migrations always run against the right database) and points Alembic at
the ORM metadata in ``app.db.models`` so ``--autogenerate`` works.

SSL: the URL is normalized through ``app.db.engine._to_psycopg_url`` so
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

from app.core.config import database_url, loaded_env_file  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.engine import _to_psycopg_url  # noqa: E402
from app.db import models  # noqa: F401,E402 — import registers all tables

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    # ALEMBIC_DATABASE_URL (env var) wins if set — handy for running
    # migrations against a second database (staging, local test DB).
    import os

    override = os.getenv("ALEMBIC_DATABASE_URL", "").strip()
    if override:
        return _to_psycopg_url(override)
    if not loaded_env_file():
        logging.getLogger("alembic").warning(
            "No .env file found — using environment variables only."
        )
    return _to_psycopg_url(database_url())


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
    """Connect and apply migrations."""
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
