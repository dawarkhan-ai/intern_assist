"""SQLAlchemy 2.0 ORM models — the Neon schema for Intern Assist.

Tables
------
users               account for each candidate (JWT auth, bcrypt hash)
candidate_profiles  user-specific candidate_profile.json equivalent
resumes             original resume PDFs stored as BYTEA (LargeBinary)
extracted_resumes   the structured resume data (resume.json equivalent)
ai_evaluations      every Ollama eligibility evaluation, per user + run
application_history persistent mirror of the (still in-memory) sessions

Design notes
------------
* SQLAlchemy 2.0 typed mappings (``Mapped[...]`` / ``mapped_column``).
* UUID primary keys via ``sa.Uuid`` (portable, real ``uuid`` type on Neon).
* JSONB for structured payloads — Neon/PostgreSQL stores and queries
  these natively.
* ``user_id`` foreign keys are what enforce per-user data isolation in
  combination with the ownership checks in the routers: every query for
  profile / resume / evaluation / history data is filtered by the id of
  the JWT-authenticated user, never by client-supplied ids.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class User(Base):
    """A registered candidate. Login = email + password (bcrypt)."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True,
                                       nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    # One row per side-table, created lazily by the API.
    profile: Mapped["CandidateProfile | None"] = relationship(
        back_populates="user", uselist=False,
        cascade="all, delete-orphan",
    )
    resume_files: Mapped[list["ResumeFile"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    extracted_resume: Mapped["ExtractedResume | None"] = relationship(
        back_populates="user", uselist=False,
        cascade="all, delete-orphan",
    )
    evaluations: Mapped[list["AIEvaluation"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    applications: Mapped[list["ApplicationHistory"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )


class CandidateProfile(Base):
    """User-specific candidate profile — the DB equivalent of
    ``data/candidate_profile.json`` (identity, education, skills, saved
    answers used by the form filler)."""

    __tablename__ = "candidate_profiles"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        unique=True, index=True, nullable=False,
    )
    # The full profile document exactly as the filler expects it.
    profile: Mapped[dict] = mapped_column(JSONB, nullable=False,
                                          default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 onupdate=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    user: Mapped[User] = relationship(back_populates="profile")


class ResumeFile(Base):
    """Original resume PDF, stored as BYTEA. Several versions can be
    kept per user; ``is_current`` marks the one used by runs."""

    __tablename__ = "resumes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100),
                                              default="application/pdf",
                                              nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True,
                                             nullable=False)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                  default=_utcnow,
                                                  server_default="now()",
                                                  nullable=False)

    user: Mapped[User] = relationship(back_populates="resume_files")


class ExtractedResume(Base):
    """The resume as structured JSON — the DB equivalent of
    ``data/resume.json``. CHANGED: filled automatically from the
    uploaded PDF (raw text + local-AI parse), no manual JSON entry."""

    __tablename__ = "extracted_resumes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        unique=True, index=True, nullable=False,
    )
    resume_file_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resumes.id", ondelete="SET NULL"),
        nullable=True,
    )
    resume: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # CHANGED — raw text extracted from the PDF (AI-evaluation ready)
    # and the outcome of the automatic parse.
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parse_status: Mapped[str] = mapped_column(String(20), default="manual",
                                              nullable=False)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                   default=_utcnow,
                                                   onupdate=_utcnow,
                                                   server_default="now()",
                                                   nullable=False)

    user: Mapped[User] = relationship(back_populates="extracted_resume")


class AIEvaluation(Base):
    """One Ollama eligibility evaluation (model decision + matching
    score), linked to the user and the application run that produced it."""

    __tablename__ = "ai_evaluations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=True,
    )
    # The 12-hex session id from the in-memory store (not a FK: anonymous
    # runs have no row in application_history either).
    session_id: Mapped[str | None] = mapped_column(String(32), index=True,
                                                   nullable=True)
    job_url: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(String(255), nullable=False)
    # NULL = the gate was skipped (model unavailable) or the verdict was
    # not parseable; the raw payload keeps everything for debugging.
    eligible: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    matching_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    user: Mapped[User | None] = relationship(back_populates="evaluations")


class ApplicationHistory(Base):
    """Persistent mirror of an application session, so run history
    survives backend restarts (sessions themselves stay in memory for
    the human-in-the-loop coordination)."""

    __tablename__ = "application_history"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=True,
    )
    session_id: Mapped[str] = mapped_column(String(32), unique=True,
                                            index=True, nullable=False)
    job_url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False,
                                        default="pending")
    current_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    events: Mapped[list | None] = mapped_column(JSONB, nullable=True,
                                                default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 onupdate=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    user: Mapped[User | None] = relationship(back_populates="applications")
