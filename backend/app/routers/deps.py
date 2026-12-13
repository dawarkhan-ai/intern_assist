"""Shared FastAPI dependencies for the routers."""

from collections.abc import Iterator

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core import security as auth_utils
from app.db.engine import DatabaseUnavailableError, session_factory


def get_db() -> Iterator[Session]:
    """Request-scoped SQLAlchemy session.

    Auth and the /me endpoints need Neon; when it is not configured or
    unreachable the client gets a clean 503 instead of a stack trace.
    """
    try:
        factory = session_factory()
    except DatabaseUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# Re-exported for convenience so routers import dependencies from one place.
get_current_user = auth_utils.get_current_user
get_optional_user = auth_utils.get_optional_user
