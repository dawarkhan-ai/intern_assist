"""Application configuration.

Reads everything from the ``.env`` file at the backend root so the
same code runs unchanged on a laptop, a server or CI. Every module
imports its settings from here instead of hardcoding paths or model
names.

NEW — Neon PostgreSQL + auth settings:
    DATABASE_URL                  Neon connection string (required for
                                  auth / persistence; the app still runs
                                  without it in legacy file/memory mode)
    DB_AUTO_CREATE                create tables at startup (default true;
                                  Alembic is the canonical path)
    DB_ECHO                       log SQL statements (default false)
    JWT_SECRET_KEY                signing key for access tokens
    JWT_ALGORITHM                 default HS256
    ACCESS_TOKEN_EXPIRE_MINUTES   token lifetime (default 60 * 24)
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# backend/  (this file lives in backend/app/config.py)
BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env from the backend root (values already in the environment win).
load_dotenv(BASE_DIR / ".env")

APP_NAME = "intern_assist-backend"

# ---------------------------------------------------------------
# Server
# ---------------------------------------------------------------
HOST = os.getenv("APP_HOST", "127.0.0.1")
PORT = int(os.getenv("APP_PORT", "8000"))

# ---------------------------------------------------------------
# Logging — used by app/logging_utils.py
# ---------------------------------------------------------------
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# ---------------------------------------------------------------
# Data files — data/candidate_profile.json, resume.json, resume.pdf
# ---------------------------------------------------------------
def _data_dir() -> Path:
    raw = Path(os.getenv("DATA_DIR", "data"))
    return raw if raw.is_absolute() else BASE_DIR / raw


DATA_DIR = _data_dir()
CANDIDATE_PROFILE_PATH = DATA_DIR / "candidate_profile.json"
RESUME_JSON_PATH = DATA_DIR / "resume.json"
RESUME_PDF_PATH = DATA_DIR / "resume.pdf"

# ---------------------------------------------------------------
# NEW — Neon Cloud PostgreSQL (SQLAlchemy 2.0 + Psycopg 3 + Alembic)
# ---------------------------------------------------------------
# Format from the Neon console:
#   postgresql://<user>:<password>@<ep-host>.aws.neon.tech/<dbname>?sslmode=require
# A missing sslmode is added by app/database.py (Neon always needs TLS).
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# true = Base.metadata.create_all() at startup (fresh Neon projects work
# without a first migration run). Schema changes should still go through
# Alembic:  cd backend && alembic upgrade head
DB_AUTO_CREATE = os.getenv("DB_AUTO_CREATE", "true").strip().lower() in {
    "1", "true", "yes", "on",
}
# Echo every SQL statement (debugging).
DB_ECHO = os.getenv("DB_ECHO", "false").strip().lower() in {
    "1", "true", "yes", "on",
}

# ---------------------------------------------------------------
# NEW — Authentication (JWT + bcrypt)
# ---------------------------------------------------------------
# MUST be changed in production: it signs every access token.
JWT_SECRET_KEY = os.getenv(
    "JWT_SECRET_KEY",
    "dev-only-insecure-secret-change-me",
)
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))

# ---------------------------------------------------------------
# Env parsing helpers (used below)
# ---------------------------------------------------------------
def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------
# Local AI model (Ollama)
# ---------------------------------------------------------------
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "phi4-mini:3.8b-q4_K_M")
# Where Ollama listens (empty = the client default http://127.0.0.1:11434).
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "")
# Per-request timeout in seconds — a hung model must not freeze a run.
OLLAMA_TIMEOUT_SECONDS = _get_int("OLLAMA_TIMEOUT_SECONDS", 120)
# true = if the model cannot be reached the eligibility gate is skipped
# and the run continues; false = a model failure fails the run.
SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE = _get_bool(
    "SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE", True
)

# ---------------------------------------------------------------
# Browser automation
# ---------------------------------------------------------------
HEADLESS_BROWSER = _get_bool("HEADLESS_BROWSER", False)
MAX_APPLICATION_PAGES = _get_int("MAX_APPLICATION_PAGES", 15)

# How long a run waits for manual action before giving up (seconds).
MANUAL_PAUSE_TIMEOUT_SECONDS = _get_int("MANUAL_PAUSE_TIMEOUT_SECONDS", 900)


def ensure_data_dir() -> None:
    """Make sure the data directory exists (used at startup)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
