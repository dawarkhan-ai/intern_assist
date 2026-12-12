"""Database engine and session factory — PostgreSQL (Neon or local).

Connects through the ``DATABASE_URL`` from ``app.core.config`` (which
reads it from the backend ``.env``; see ``.env.example``):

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

CHANGED — no legacy mode: the database is REQUIRED. Startup fails fast
with the exact reason (missing .env, bad host, wrong password) instead
of quietly running file-based.
"""

import logging
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit, parse_qs, urlencode

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.core.config import DB_ECHO, database_url
from app.db.base import Base

logger = logging.getLogger("db")


class DatabaseUnavailableError(RuntimeError):
    """Raised when an operation needs the database but it is unreachable."""


def _to_psycopg_url(url: str) -> str:
    """Rewrite ``postgresql://`` / ``postgres://`` to the Psycopg 3
    dialect (``postgresql+psycopg://``) and make sure ``sslmode`` is set
    for TCP connections — Neon always requires TLS. Unix-socket URLs
    (local test databases) have no netloc host and are left alone."""
    if not url:
        return url
    parts = urlsplit(url)
    if parts.scheme not in ("postgresql", "postgres"):
        return url
    query = parse_qs(parts.query)
    if parts.netloc and parts.hostname and not parts.hostname.startswith("/"):
        query.setdefault("sslmode", ["require"])
    return urlunsplit((
        "postgresql+psycopg",
        parts.netloc,
        parts.path,
        urlencode(query, doseq=True),
        parts.fragment,
    ))


def _sslmode_from_url(url: str) -> str:
    query = parse_qs(urlsplit(url).query)
    return query.get("sslmode", ["require"])[0]


def _safe_host(url: str) -> str:
    """Log the host without credentials."""
    netloc = urlsplit(url).netloc
    if "@" in netloc:
        return netloc.split("@", 1)[1]
    return netloc


def make_engine() -> Engine:
    """Build the engine and verify connectivity. Raises on any failure —
    the caller (init_db / alembic) turns it into a clear startup error."""
    url = _to_psycopg_url(database_url())
    connect_args = {}
    if url.startswith("postgresql"):
        # Neon always requires TLS (psycopg reads sslmode from the URL
        # too — this is the belt-and-braces default). Unix-socket test
        # databases (no TCP host in the URL) are excluded.
        hostname = urlsplit(url).hostname
        if hostname and not hostname.startswith("/"):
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
    logger.info("Connected to PostgreSQL — %s", _safe_host(url))
    return engine


# Shared engine / session factory, created by init_db() at startup.
engine: Engine | None = None
_session_factory: sessionmaker | None = None
_init_lock = threading.Lock()
_init_done = False


def _ensure_init() -> None:
    """Build the engine once per process. Startup calls init_db() and a
    failure there is fatal; after a successful init this is a no-op."""
    global engine, _session_factory, _init_done
    with _init_lock:
        if _init_done:
            return
        engine = make_engine()
        _session_factory = sessionmaker(
            bind=engine, expire_on_commit=False, autoflush=False,
        )
        _init_done = True


def is_available() -> bool:
    """True once the engine exists AND a ping currently succeeds.

    Neon's free plan can park the compute between requests, so a stale
    engine is detected here with a cheap ``SELECT 1`` instead of failing
    inside a handler. If the engine was never built (called before
    startup finished) this returns False."""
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
    the database is not initialised. Used by the routers' ``get_db``
    dependency, which converts the error into HTTP 503."""
    if not _init_done:
        raise DatabaseUnavailableError(
            "Database is not initialised (startup did not complete)."
        )
    return _session_factory


def get_session():
    """Yield a SQLAlchemy session; commit on success, rollback on error.

    Intended for FastAPI ``Depends(...)``.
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
    (runner threads, the session store)."""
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


def init_db() -> None:
    """Startup hook: build the engine, verify connectivity and
    (optionally) create tables.

    ``DB_AUTO_CREATE`` (default true) issues ``Base.metadata.create_all``
    so a fresh database works without running Alembic first. Alembic
    (``backend/alembic/``) is the canonical way to manage schema changes.

    Raises RuntimeError with a human-readable reason when the database
    cannot be reached — the app no longer starts without it.
    """
    _ensure_init()
    try:
        from app.db import models  # noqa: F401 — register tables on Base

        from app.core.config import DB_AUTO_CREATE

        if DB_AUTO_CREATE:
            Base.metadata.create_all(bind=engine)
            logger.info("Database schema verified/created (create_all).")
    except Exception as exc:  # noqa: BLE001 — turn everything into a
        # clear startup failure instead of half-running the app.
        raise RuntimeError(
            f"Database is configured but not usable: {exc}"
        ) from exc
