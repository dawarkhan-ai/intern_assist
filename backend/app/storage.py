"""Data access layer.

Reads the candidate's data for a run. Since the Neon integration the
preferred source is the database (per-user rows, keyed by the
authenticated user id); the ``data/`` files stay as fallback so the
project keeps working without a database, exactly as before:

    Neon (per user)                     legacy files (no auth / no DB)
    candidate_profiles.profile    ←→    data/candidate_profile.json
    extracted_resumes.resume      ←→    data/resume.json
    resumes.content (BYTEA PDF)   ←→    data/resume.pdf
"""

import json
from pathlib import Path

from app import db_service
from app.config import (
    CANDIDATE_PROFILE_PATH,
    DATA_DIR,
    RESUME_JSON_PATH,
    RESUME_PDF_PATH,
)


class StorageError(Exception):
    """Raised when neither the DB nor the data file can provide the data."""


def _load_json(path: Path, label: str):
    if not path.is_file():
        raise StorageError(f"{label} not found at {path}")
    try:
        with open(path, "r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as exc:
        raise StorageError(f"{label} at {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise StorageError(f"{label} at {path} must be a JSON object")
    return data


# ---------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------
def load_candidate_profile(user_id: str | None = None,
                           path: Path | str | None = None):
    """Candidate profile for a run.

    With ``user_id``: the user's row from Neon (falls back to the file
    only if the user has no profile stored yet). Without: the legacy
    ``data/candidate_profile.json``.
    """
    if user_id:
        profile = db_service.get_profile(user_id)
        if profile:
            return profile
    return _load_json(Path(path) if path else CANDIDATE_PROFILE_PATH,
                      "Candidate profile")


# ---------------------------------------------------------------
# Extracted resume (structured JSON)
# ---------------------------------------------------------------
def load_resume(user_id: str | None = None, path: Path | str | None = None):
    """Resume as structured JSON.

    With ``user_id``: the user's extracted_resume row from Neon (falls
    back to the file only if none stored yet). Without: the legacy
    ``data/resume.json``.
    """
    if user_id:
        resume = db_service.get_extracted_resume(user_id)
        if resume:
            return resume
    return _load_json(Path(path) if path else RESUME_JSON_PATH, "Resume JSON")


# ---------------------------------------------------------------
# Original resume PDF
# ---------------------------------------------------------------
def resume_pdf_path(user_id: str | None = None,
                    check_exists: bool = True) -> Path:
    """Path to a resume PDF for the upload widget.

    With ``user_id``: the user's current BYTEA PDF from Neon is cached
    to ``data/resume_cache/<user_id>.pdf`` (Playwright needs a real file
    to upload). Without: the legacy ``data/resume.pdf``.
    """
    if user_id:
        row = db_service.get_current_resume_file(user_id)
        if row is not None:
            cache_dir = DATA_DIR / "resume_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            cache_path = cache_dir / f"{user_id}.pdf"
            cache_path.write_bytes(row.content)
            return cache_path
    if check_exists and not RESUME_PDF_PATH.is_file():
        raise StorageError(f"Resume PDF not found at {RESUME_PDF_PATH}")
    return RESUME_PDF_PATH


def resume_pdf_bytes(user_id: str | None = None) -> bytes | None:
    """Raw PDF bytes (DB version first, file fallback). None when the
    user has no stored PDF and no legacy file exists."""
    if user_id:
        row = db_service.get_current_resume_file(user_id)
        if row is not None:
            return bytes(row.content)
    if RESUME_PDF_PATH.is_file():
        return RESUME_PDF_PATH.read_bytes()
    return None
