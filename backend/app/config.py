"""Application configuration — Step 1.

Reads everything from the ``.env`` file at the backend root so the
same code runs unchanged on a laptop, a server or CI. Every module
imports its settings from here instead of hardcoding paths or model
names.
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
# Local AI model (Ollama)
# ---------------------------------------------------------------
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "phi4-mini:3.8b-q4_K_M")

# ---------------------------------------------------------------
# Browser automation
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


HEADLESS_BROWSER = _get_bool("HEADLESS_BROWSER", False)
MAX_APPLICATION_PAGES = _get_int("MAX_APPLICATION_PAGES", 15)

# How long a run waits for manual action before giving up (seconds).
MANUAL_PAUSE_TIMEOUT_SECONDS = _get_int("MANUAL_PAUSE_TIMEOUT_SECONDS", 900)


def ensure_data_dir() -> None:
    """Make sure the data directory exists (used at startup)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
