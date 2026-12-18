"""Application configuration — the single source of every setting.

All values come from a ``.env`` file (or real environment variables,
which always win). The loader is deliberately forgiving about *where*
the ``.env`` file lives, because a missing/wrongly-named ``.env`` was
the #1 setup problem ("DATABASE_URL is not set" even though the string
was pasted somewhere):

    backend/.env            ← canonical location
    intern_assist/.env      ← repo root also works
    ./env                   ← wherever uvicorn was started
    .env.txt                ← common Windows Notepad "hidden extension"

``load_env_file()`` reports which file it loaded, and ``database_url()``
fails with an error that lists every path searched — instead of the app
silently starting without a database.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# backend/  (this file lives in backend/app/core/config.py — three
# levels up from the file)
BASE_DIR = Path(__file__).resolve().parents[2]
# repo root (backend/..)
PROJECT_DIR = BASE_DIR.parent

APP_NAME = "intern_assist-backend"

# ---------------------------------------------------------------
# .env discovery — robust against the usual mistakes
# ---------------------------------------------------------------
ENV_CANDIDATE_PATHS = [
    BASE_DIR / ".env",          # backend/.env          (canonical)
    PROJECT_DIR / ".env",       # intern_assist/.env    (repo root)
    Path.cwd() / ".env",        # wherever uvicorn was started
    BASE_DIR / ".env.txt",      # Windows "hidden extension" mistake
    PROJECT_DIR / ".env.txt",
]

_loaded_env_file: Path | None = None


def _normalise_env_lines(path: Path) -> None:
    """Repair common one-line mistakes in place, so a hand-edited .env
    works instead of silently producing an empty DATABASE_URL:

    * ``DATABASE_URL = postgres://...``  → ``DATABASE_URL=postgres://...``
    * ``DATABASE_URL: postgres://...``   → ``DATABASE_URL=postgres://...``
    * a UTF-8 BOM from Notepad is stripped by reading with utf-8-sig
    """
    try:
        raw = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    fixed = []
    changed = False
    for line in raw:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") \
                and ("=" in stripped or ":" in stripped):
            name, sep, value = (
                stripped.partition("=") if "=" in stripped
                else stripped.partition(":")
            )
            name = name.strip()
            value = value.strip()
            if name and " " not in name:
                new_line = f"{name}={value}"
                if new_line != line:
                    changed = True
                line = new_line
        fixed.append(line)
    if changed:
        path.write_text("\n".join(fixed) + "\n", encoding="utf-8")


def load_env_file() -> Path | None:
    """Load the first .env found. Returns the path that was loaded
    (None = none found; the fail-fast check reports it later)."""
    global _loaded_env_file
    if _loaded_env_file is not None:
        return _loaded_env_file
    for candidate in ENV_CANDIDATE_PATHS:
        if candidate.is_file():
            _normalise_env_lines(candidate)
            load_dotenv(candidate, override=False)
            _loaded_env_file = candidate
            break
    return _loaded_env_file


load_env_file()


def _searched_paths_hint() -> str:
    return "\n".join(f"  - {p}" for p in ENV_CANDIDATE_PATHS)


def database_url() -> str:
    """The Neon connection string, or a hard error explaining where the
    ``.env`` file was expected. Every entry point (uvicorn startup,
    Alembic, CLI) goes through here, so the failure message is always
    the same one."""
    url = os.getenv("DATABASE_URL", "").strip().strip('"').strip("'")
    if not url:
        extra = ""
        if _loaded_env_file is not None and _loaded_env_file.name != ".env":
            extra = (
                f"\nNOTE: the config file found is "
                f"'{_loaded_env_file}' — rename it to '.env' "
                "(no extension) and re-run."
            )
        raise RuntimeError(
            "DATABASE_URL is not set — the backend cannot start without "
            "its PostgreSQL database (Neon or local).\n"
            "Searched for a .env file at:\n"
            f"{_searched_paths_hint()}\n"
            "Copy backend/.env.example to backend/.env and paste your "
            "connection string:\n"
            "  DATABASE_URL=postgresql://USER:PASSWORD@HOST/dbname?sslmode=require"
            f"{extra}"
        )
    return url


def loaded_env_file() -> Path | None:
    """The .env file that was loaded (None = none found)."""
    return _loaded_env_file


# ---------------------------------------------------------------
# Server
# ---------------------------------------------------------------
HOST = os.getenv("APP_HOST", "127.0.0.1")
PORT = int(os.getenv("APP_PORT", "8000"))

# ---------------------------------------------------------------
# Local cache — the resume PDF is cached to a real file here because
# Playwright's upload widget needs a file path. Small and disposable.
# ---------------------------------------------------------------
DATA_CACHE_DIR = Path(os.getenv(
    "DATA_CACHE_DIR", str(BASE_DIR / "data" / "resume_cache")))

# ---------------------------------------------------------------
# Logging — used by app.core.logging_utils
# ---------------------------------------------------------------
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

# ---------------------------------------------------------------
# Database (PostgreSQL / Neon) — required, no legacy fallback
# ---------------------------------------------------------------
# Format from the Neon console:
#   postgresql://<user>:<password>@<ep-host>.aws.neon.tech/<dbname>?sslmode=require
# A missing sslmode is added by app.db.engine (Neon always needs TLS).
DB_AUTO_CREATE = os.getenv("DB_AUTO_CREATE", "true").strip().lower() in {
    "1", "true", "yes", "on",
}
DB_ECHO = os.getenv("DB_ECHO", "false").strip().lower() in {
    "1", "true", "yes", "on",
}

# ---------------------------------------------------------------
# Authentication (JWT + bcrypt)
# ---------------------------------------------------------------
# MUST be changed in production: it signs every access token.
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "dev-only-insecure-secret-change-me")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "1440"))

# ---------------------------------------------------------------
# Env parsing helpers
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


def _get_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


# ---------------------------------------------------------------
# Local AI model (Ollama)
# ---------------------------------------------------------------
# CHANGED — the local AI now runs on the USER'S machine and the
# BROWSER does the inference (frontend/src/lib/localAI.ts). The
# backend-side Ollama client below is only the FALLBACK for a native
# same-machine deployment; the primary path is the AI bridge
# (app/services/ai_broker.py): the backend parks the prompt, the
# frontend polls it, runs it on the user's Ollama and posts the answer
# back. See the "AI bridge" section in the README.
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "phi4-mini:3.8b-q4_K_M")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "")
OLLAMA_TIMEOUT_SECONDS = _get_int("OLLAMA_TIMEOUT_SECONDS", 120)
SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE = _get_bool(
    "SKIP_ELIGIBILITY_IF_MODEL_UNAVAILABLE", True
)

# How long a run waits for the user's BROWSER to answer one AI bridge
# request (browser poll + local inference on the user's machine). On
# timeout the run falls back to the backend-side Ollama client (when
# reachable) or skips the AI step — a run never hangs on the bridge.
AI_BRIDGE_TIMEOUT_SECONDS = _get_int("AI_BRIDGE_TIMEOUT_SECONDS", 90)

# ---------------------------------------------------------------
# Browser automation
# ---------------------------------------------------------------
HEADLESS_BROWSER = _get_bool("HEADLESS_BROWSER", False)
MAX_APPLICATION_PAGES = _get_int("MAX_APPLICATION_PAGES", 15)
MANUAL_PAUSE_TIMEOUT_SECONDS = _get_int("MANUAL_PAUSE_TIMEOUT_SECONDS", 900)

# ---------------------------------------------------------------
# NEW — Remote Browser Control (VNC + noVNC)
# ---------------------------------------------------------------
# true (default) = each run gets its own virtual X display + VNC server,
# and the frontend can watch/control the automated browser live via
# noVNC. Falls back to the old local-Chrome-window behaviour when the
# host lacks Xvfb/x11vnc, so nothing breaks.
REMOTE_BROWSER_CONTROL = _get_bool("REMOTE_BROWSER_CONTROL", True)
# Virtual screen size for each session's Xvfb display.
VNC_SCREEN_WIDTH = _get_int("VNC_SCREEN_WIDTH", 1280)
VNC_SCREEN_HEIGHT = _get_int("VNC_SCREEN_HEIGHT", 800)
# X display numbers reserved for session VNC pairs (:20 … :70).
VNC_DISPLAY_MIN = _get_int("VNC_DISPLAY_MIN", 20)
VNC_DISPLAY_MAX = _get_int("VNC_DISPLAY_MAX", 70)
# Read buffer for the WebSocket ⇄ VNC byte pump (64 KiB chunks).
VNC_WS_BRIDGE_BUFFER = _get_int("VNC_WS_BRIDGE_BUFFER", 65536)
# Where the noVNC static files (vnc.html + app/) live. The Debian/Ubuntu
# package installs them at /usr/share/novnc; a manual install can point
# anywhere. Missing folder → the embedded view shows a hint instead.
NOVNC_STATIC_DIR = os.getenv("NOVNC_STATIC_DIR", "/usr/share/novnc")

# NEW — auto-continue on shared-browser actions: while a run is paused
# in ``awaiting_manual_action`` a watcher observes the shared browser
# over CDP (see app/services/interaction_watch.py). When the user
# clicks a Next/Submit-style button or the form page changes, the run
# resumes BY ITSELF — no trip to the Resume button. false → the manual
# Resume button is the only way forward (the old behaviour).
AUTO_CONTINUE_SHARED_BROWSER = _get_bool("AUTO_CONTINUE_SHARED_BROWSER", True)
# How long the watcher waits after a pause before it starts comparing
# page fingerprints (the freshly filled page must settle first, and the
# user needs a moment to orient).
AUTO_CONTINUE_GRACE_SECONDS = _get_float("AUTO_CONTINUE_GRACE_SECONDS", 12.0)
