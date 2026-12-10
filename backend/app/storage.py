"""Data access layer.

All reads of the candidate's data files go through here, and the file
locations come from ``app.config`` (which reads them from ``.env``):

    data/candidate_profile.json   → candidate profile
    data/resume.json              → resume as structured JSON
    data/resume.pdf               → resume file used for the upload widget
"""

import json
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


def load_candidate_profile(path: Path | str | None = None):
    """Load data/candidate_profile.json (profile, education, skills,
    precomputed application answers)."""
    return _load_json(Path(path) if path else CANDIDATE_PROFILE_PATH,
                      "Candidate profile")


def load_resume(path: Path | str | None = None):
    """Load data/resume.json (the resume as structured JSON)."""
    return _load_json(Path(path) if path else RESUME_JSON_PATH, "Resume JSON")


def resume_pdf_path(check_exists: bool = True) -> Path:
    """Path to data/resume.pdf — passed to the filler for the
    resume-upload widget."""
    if check_exists and not RESUME_PDF_PATH.is_file():
        raise StorageError(f"Resume PDF not found at {RESUME_PDF_PATH}")
    return RESUME_PDF_PATH
