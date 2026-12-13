"""Declarative base for all ORM models (SQLAlchemy 2.0 style)."""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """All app.db.models classes register their tables here; the engine
    (app.db.engine) and Alembic (alembic/env.py) both use this metadata."""
