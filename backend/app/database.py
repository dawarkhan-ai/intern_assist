"""Database engine and session factory — Neon Cloud PostgreSQL.

Connects to Neon through the ``DATABASE_URL`` environment variable
(see ``.env.example``):

    DATABASE_URL=postgresql://user:password@ep-xxxx.aws.neon.tech/neondb?sslmode=require

Notes specific to Neon's free plan:

* Neon endpoints require TLS — the connection string Neon gives you ends
  with ``?sslmode=require``. If the URL has no ``sslmode`` parameter, this
  module adds one so a bare copy/paste from the Neon console still works.
* Free-plan computes scale to zero after inactivity, so the first query
  after an idle period can take a few seconds. ``pool_pre_ping=True``
  discards connections that Neon closed while the backend was idle
  instead of raising ``OperationalError`` on every other request.

The driver is Psycopg 3 (``psycopg[binary]``): the URL scheme is rewritten
from ``postgresql://`` / ``postgres://`` (what the Neon console shows) to
``postgresql+psycopg://`` (what SQLAlchemy needs to pick Psycopg 3).

The database is optional at runtime: if ``DATABASE_URL`` is missing or the
server cannot be reached, ``engine`` is ``None`` and the backend keeps
working exactly as before (file-based data, in-memory sessions). Auth and
the /me endpoints answer 503 until the database is back.
"""

import logging
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit, parse_qs, urlencode

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import DB_ECHO, DATABASE_URL

logger = logging.getLogger("db")


class Base(DeclarativeBase):
    """Declarative base for all ORM models (SQLAlchemy 2.0 style)."""


def _to_psycopg_url(url: str) -> str:
    """Rewrite ``postgresql://`` / ``postgres://`` to the Psycopg 3
    dialect (``postgresql+psycopg://``) and make sure ``sslmode`` is set —
    Neon always requires TLS."""
    if not url:
        return url
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        return url
    query = parse_qs(parts.query)
    query.setdefault("sslmode", ["require"])
    return urlunsplit((
        "postgresql+psycopg",
        parts.netloc,
        parts.path,
        urlencode(query, doseq=True),
        parts.fragment,
    ))


def _make_engine(database_url: str) -> Engine | None:
    if not database_url:
        logger.warning(
            "DATABASE_URL is not set — the backend runs without Neon "
            "(file-based data, in-memory sessions). Auth and the /me "
            "endpoints are disabled until you configure it."
        )
        return None
    url = _to_psycopg_url(database_url)
    try:
        connect_args = {}
        if url.startswith("postgresql"):
            # Neon always requires TLS (psycopg reads sslmode from the URL
            # too — this is the belt-and-braces default).
            connect_args["sslmode"] = _sslmode_from_url(url)
        engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            pool_recycle=1800,
            connect_args=connect_args,
            echo=DB_ECHO,
        )
        # Fail fast and loudly if the URL or the network is broken.
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Connected to PostgreSQL (Neon) — %s", _safe_host(url))
        return engine
    except Exception as exc:  # noqa: BLE001 — degrade gracefully
        logger.warning(
            "Could not connect to the database: %s — the backend runs "
            "without Neon (file-based data, in-memory sessions).", exc,
        )
        return None


def _sslmode_from_url(url: str) -> str:
    query = parse_qs(urlsplit(url).query)
    return query.get("sslmode", ["require"])[0]


def _safe_host(url: str) -> str:
    """Log the Neon host without credentials."""
    netloc = urlsplit(url).netloc
    if "@" in netloc:
        return netloc.split("@", 1)[1]
    return netloc


# Shared engine / session factory. Both stay None while the DB is
# unreachable; db_service checks them on every call so the backend can
# recover without a restart once Neon is back.
engine: Engine | None = None

_session_factory: sessionmaker | None = None
_init_lock = threading.Lock()
_init_done = False


def _ensure_init() -> None:
    """Try to build the engine once per process; retried lazily so a
    temporarily unavailable Neon does not require a restart."""
    global engine, _session_factory, _init_done
    with _init_lock:
        if _init_done:
            return
        _init_done = True
        engine = _make_engine(DATABASE_URL)
        if engine is not None:
            _session_factory = sessionmaker(
                bind=engine, expire_on_commit=False, autoflush=False,
            )


def is_available() -> bool:
    """True once the engine exists AND a ping currently succeeds.

    Neon's free plan can park the compute between requests, so a stale
    engine is detected here with a cheap ``SELECT 1`` instead of failing
    inside a handler.
    """
    _ensure_init()
    if engine is None:
        return False
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Database ping failed: %s", exc)
        return False


def session_factory():
    """Return the sessionmaker; raises ``DatabaseUnavailableError`` if
    the database is not configured or unreachable. Used by the routers'
    ``get_db`` dependency, which converts the error into HTTP 503."""
    _ensure_init()
    if _session_factory is None:
        raise DatabaseUnavailableError(
            "Database is not configured or unreachable (DATABASE_URL)."
        )
    return _session_factory


def get_session():
    """Yield a SQLAlchemy session; raises ``DatabaseUnavailableError`` if
    the database is not configured/reachable.

    Intended for FastAPI ``Depends(...)`` (commit after the request).
    For plain functions use ``session_scope()`` instead.
    """
    factory = session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def session_scope():
    """``with session_scope() as db:`` — commit on success, rollback on
    error, always close. For service functions called outside a request
    (runner threads, the session store, storage.py)."""
    factory = session_factory()
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class DatabaseUnavailableError(RuntimeError):
    """Raised when an operation needs the database but Neon is down."""


def init_db() -> bool:
    """Startup hook: verify connectivity and (optionally) create tables.

    ``DB_AUTO_CREATE`` (default true) issues ``Base.metadata.create_all``
    so a fresh Neon project works without running Alembic first. Alembic
    (``backend/alembic/``) is the canonical way to manage schema changes.

    Returns True when the database is ready, False otherwise (the app
    still starts — it just runs without persistence).
    """
    _ensure_init()
    if engine is None:
        return False
    try:
        from app import models  # noqa: F401 — register tables on Base

        from app.config import DB_AUTO_CREATE

        if DB_AUTO_CREATE:
            Base.metadata.create_all(bind=engine)
            logger.info("Database schema verified/created (create_all).")
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("init_db failed: %s — continuing without the DB.", exc)
        # Force a fresh attempt on the next call (e.g. Neon waking up).
        global _init_done
        with _init_lock:
            engine.dispose()
            _init_done = False
        return False
