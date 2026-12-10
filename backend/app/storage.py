"""Data access layer — Step 3.

Replaces the old ``app/project_utility.py``. All reads and writes of the
candidate's data files go through here, and the file locations come from
``app.config`` (which reads them from ``.env``) instead of being hardcoded
on the caller side:

    data/candidate_profile.json   → load / save candidate profile
    data/resume.json              → load / save resume (was temp_resume.json)
    data/resume.pdf               → resume file used for upload (was temp_resume.pdf)
"""

import json
import os
import tempfile
from pathlib import Path

from app.config import (
    CANDIDATE_PROFILE_PATH,
    RESUME_JSON_PATH,
    RESUME_PDF_PATH,
)


class StorageError(Exception):
    """Raised when a data file is missing or contains invalid JSON."""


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


def _save_json(path: Path, data) -> None:
    """Write JSON atomically (temp file + rename) so a crash never
    leaves a half-written data file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=4, ensure_ascii=False)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


# ---------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------
def load_candidate_profile(path: Path | str | None = None):
    """Load data/candidate_profile.json (profile, education, skills,
    precomputed application answers)."""
    return _load_json(Path(path) if path else CANDIDATE_PROFILE_PATH,
                      "Candidate profile")


def save_candidate_profile(profile, path: Path | str | None = None) -> None:
    _save_json(Path(path) if path else CANDIDATE_PROFILE_PATH, profile)


# ---------------------------------------------------------------
# Resume
# ---------------------------------------------------------------
def load_resume(path: Path | str | None = None):
    """Load data/resume.json (the resume as structured JSON)."""
    return _load_json(Path(path) if path else RESUME_JSON_PATH, "Resume JSON")


def save_resume(resume, path: Path | str | None = None) -> None:
    _save_json(Path(path) if path else RESUME_JSON_PATH, resume)


def resume_pdf_path(check_exists: bool = True) -> Path:
    """Path to data/resume.pdf — passed to the filler for the
    resume-upload widget."""
    if check_exists and not RESUME_PDF_PATH.is_file():
        raise StorageError(f"Resume PDF not found at {RESUME_PDF_PATH}")
    return RESUME_PDF_PATH


# ---------------------------------------------------------------
# Backwards-compatible aliases (old project_utility.py names)
# ---------------------------------------------------------------
fetch_candidate_profile = load_candidate_profile
fetch_resume = load_resume
