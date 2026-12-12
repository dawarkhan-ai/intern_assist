"""Data access layer for application runs.

CHANGED — database-only (legacy file fallback removed): every run reads
the candidate's data from the authenticated user's rows in PostgreSQL.
The old ``data/candidate_profile.json`` / ``resume.json`` / ``resume.pdf``
files are no longer read; a run started without a login is rejected by
the API before storage is ever called.

    Neon (per user)
    profile_* tables (assembled dict)   → load_candidate_profile()
    resume_* tables (assembled dict)    → load_resume()
    resumes.content (BYTEA PDF)         → resume_pdf_path() / bytes
"""

from pathlib import Path

from app.db import repository as db_service
from app.core.config import DATA_CACHE_DIR


class StorageError(Exception):
    """Raised when the requested data is not in the database."""


# ---------------------------------------------------------------
# Candidate profile (structured profile_* tables, assembled dict)
# ---------------------------------------------------------------
def load_candidate_profile(user_id: str) -> dict:
    """Candidate profile for a run — always the authenticated user's
    structured rows, assembled into the shape the filler consumes."""
    profile = db_service.profile_as_dict(user_id)
    if not profile:
        raise StorageError(
            "No candidate profile stored for this user — fill it in the "
            "'My data' tab (PUT /me/profile) before starting a run.")
    return profile


# ---------------------------------------------------------------
# Parsed resume (structured resume_* tables, assembled dict)
# ---------------------------------------------------------------
def load_resume(user_id: str) -> dict:
    """Structured resume for a run — the user's parsed resume rows."""
    resume = db_service.resume_as_dict(user_id)
    if not resume:
        raise StorageError(
            "No parsed resume stored for this user — upload the resume "
            "PDF in the 'My data' tab (POST /me/resume) before starting "
            "a run.")
    return resume


# ---------------------------------------------------------------
# Original resume PDF (BYTEA)
# ---------------------------------------------------------------
def resume_pdf_path(user_id: str, check_exists: bool = True) -> Path:
    """Path to the user's current BYTEA PDF, cached to
    ``data/resume_cache/<user_id>.pdf`` (Playwright needs a real file
    to upload)."""
    row = db_service.get_current_resume_file(user_id)
    if row is None:
        raise StorageError(
            "No resume PDF uploaded for this user — POST /me/resume.")
    cache_dir = DATA_CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{user_id}.pdf"
    cache_path.write_bytes(row.content)
    return cache_path


def resume_pdf_bytes(user_id: str) -> bytes | None:
    """Raw PDF bytes for the user's current resume (None if absent)."""
    row = db_service.get_current_resume_file(user_id)
    if row is not None:
        return bytes(row.content)
    return None
