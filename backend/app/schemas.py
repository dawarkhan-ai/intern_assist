"""Pydantic schemas for the auth and user-data API."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


# ---------------------------------------------------------------
# Auth
# ---------------------------------------------------------------
class UserCreate(BaseModel):
    """POST /auth/signup payload."""
    email: EmailStr
    password: str = Field(min_length=8, max_length=72,
                          description="At least 8 characters (bcrypt limit 72 bytes).")
    full_name: str | None = Field(default=None, max_length=255)


class UserOut(BaseModel):
    """User as returned by the API (never the password hash)."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    created_at: datetime


class Token(BaseModel):
    """POST /auth/login response."""
    access_token: str
    token_type: str = "bearer"


class TokenData(BaseModel):
    """What is stored inside the JWT."""
    user_id: str | None = None


# ---------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------
class CandidateProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    profile: dict
    updated_at: datetime


class CandidateProfileIn(BaseModel):
    """PUT /me/profile — the full candidate_profile.json document."""
    profile: dict


# ---------------------------------------------------------------
# Resume (original PDF + extracted data)
# ---------------------------------------------------------------
class ResumeFileOut(BaseModel):
    """Metadata only — the bytes are served by GET /me/resume/pdf."""
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    content_type: str
    file_size: int
    is_current: bool
    uploaded_at: datetime


class ExtractedResumeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    resume: dict
    extracted_at: datetime
    # NEW — automatic parse info (raw PDF text + outcome)
    raw_text: str = ""
    parse_status: str = "manual"  # manual | parsed | failed
    parse_error: str | None = None


class ExtractedResumeIn(BaseModel):
    """PUT /me/resume/extracted — the structured resume JSON
    (the resume.json equivalent) used by eligibility + filler."""
    resume: dict


class ParsedResumeIn(BaseModel):
    """POST /me/resume/parse — the structured resume the user's BROWSER
    parsed with their own local Ollama (the local AI no longer runs on
    the backend). Optional on the endpoint: without a body the backend
    falls back to its own server-side parse (native deployments)."""
    resume: dict


# ---------------------------------------------------------------
# AI evaluations & application history
# ---------------------------------------------------------------
class AIEvaluationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    session_id: str | None
    job_url: str
    model: str
    eligible: bool | None
    reason: str | None
    matching_score: int | None
    raw_result: dict | None
    created_at: datetime


class ApplicationHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    session_id: str
    job_url: str
    status: str
    current_page: int | None
    last_message: str | None
    error: str | None
    result: dict | None
    events: list | None
    created_at: datetime
    updated_at: datetime
