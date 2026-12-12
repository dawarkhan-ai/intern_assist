"""SQLAlchemy 2.0 ORM models — the PostgreSQL schema for Intern Assist.

Tables
------
users                        accounts (JWT auth, bcrypt hash)
resumes                      original resume PDFs stored as BYTEA
resume_infos                 parsed resume: personal info + parse status
resume_skills / _educations / _experiences / _projects /
resume_certifications        parsed resume: structured sections
resume_project_technologies  technologies per resume project (ordered)
profile_infos                candidate profile: personal info fields
profile_extras               candidate profile: free-form key/value rows
profile_skills / _educations / _experiences / _projects /
profile_certifications       candidate profile: structured sections
profile_project_technologies technologies per profile project (ordered)
profile_answers              saved application answers (question/answer)
ai_evaluations               every Ollama eligibility evaluation
application_history          persistent mirror of application sessions

CHANGED — structured storage (no JSON dumps): the parsed resume and the
candidate profile used to live in a single JSONB column each. They are
now proper relational tables: one row per skill, education entry,
experience entry, project, certification and saved answer. The API
shapes (``profile`` / ``resume`` dicts) are assembled from these rows by
``app.db.repository`` so the frontend and the form filler are unaffected.

Design notes
------------
* SQLAlchemy 2.0 typed mappings (``Mapped[...]`` / ``mapped_column``).
* UUID primary keys via ``sa.Uuid`` (portable, real ``uuid`` type on Neon).
* ``user_id`` foreign keys (CASCADE) enforce per-user data isolation
  together with the ownership checks in the routers: every query is
  filtered by the id of the JWT-authenticated user, never by
  client-supplied ids.
* ``position`` columns keep the user's ordering of list sections.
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


# ---------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------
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

    resume_file_rows: Mapped[list["ResumeFile"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    resume_info: Mapped["ResumeInfo | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan",
    )
    profile_info: Mapped["ProfileInfo | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan",
    )
    evaluations: Mapped[list["AIEvaluation"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )
    applications: Mapped[list["ApplicationHistory"]] = relationship(
        back_populates="user", cascade="all, delete-orphan",
    )


# ---------------------------------------------------------------
# Original resume PDF (BYTEA)
# ---------------------------------------------------------------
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

    user: Mapped[User] = relationship(back_populates="resume_file_rows")


# ---------------------------------------------------------------
# Parsed resume — structured rows (was: extracted_resumes.resume JSONB)
# ---------------------------------------------------------------
class ResumeInfo(Base):
    """One parsed resume per user: personal information + the raw PDF
    text and the outcome of the automatic parse."""

    __tablename__ = "resume_infos"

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
    full_name: Mapped[str] = mapped_column(String(255), default="",
                                           nullable=False)
    email: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    location: Mapped[str] = mapped_column(String(255), default="",
                                          nullable=False)
    linkedin: Mapped[str] = mapped_column(String(255), default="",
                                          nullable=False)
    github: Mapped[str] = mapped_column(String(255), default="",
                                        nullable=False)
    portfolio: Mapped[str] = mapped_column(String(255), default="",
                                           nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    # Raw text extracted from the PDF (AI-evaluation ready) and the
    # outcome of the automatic parse.
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parse_status: Mapped[str] = mapped_column(String(20), default="manual",
                                              nullable=False)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                   default=_utcnow,
                                                   onupdate=_utcnow,
                                                   server_default="now()",
                                                   nullable=False)

    user: Mapped[User] = relationship(back_populates="resume_info")
    # NOTE: the section rows (skills/education/…) are queried directly
    # by user_id in app.db.repository — no ORM relationship needed here,
    # which keeps the 1-user → N-section-rows mapping simple.


class _ResumeSectionRow(Base):
    """Abstract helper — NOT a table. Common columns of the resume
    section rows (all keyed by user, ordered by ``position``)."""

    __abstract__ = True

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ResumeSkill(_ResumeSectionRow):
    __tablename__ = "resume_skills"

    name: Mapped[str] = mapped_column(String(255), nullable=False)


class ResumeEducation(_ResumeSectionRow):
    __tablename__ = "resume_educations"

    degree: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    institution: Mapped[str] = mapped_column(String(255), default="",
                                             nullable=False)
    year: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    grade: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class ResumeExperience(_ResumeSectionRow):
    __tablename__ = "resume_experiences"

    role: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    company: Mapped[str] = mapped_column(String(255), default="",
                                         nullable=False)
    duration: Mapped[str] = mapped_column(String(64), default="",
                                          nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ResumeProject(_ResumeSectionRow):
    __tablename__ = "resume_projects"

    name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    technologies: Mapped[list["ResumeProjectTechnology"]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ResumeProjectTechnology.position",
    )


class ResumeProjectTechnology(Base):
    """One technology per row, ordered — fully relational, no arrays."""

    __tablename__ = "resume_project_technologies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resume_projects.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    project: Mapped[ResumeProject] = relationship(
        back_populates="technologies")


class ResumeCertification(_ResumeSectionRow):
    __tablename__ = "resume_certifications"

    name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    issuer: Mapped[str] = mapped_column(String(255), default="",
                                        nullable=False)
    year: Mapped[str] = mapped_column(String(64), default="", nullable=False)


# ---------------------------------------------------------------
# Candidate profile — structured rows (was: candidate_profiles.profile JSONB)
# ---------------------------------------------------------------
class ProfileInfo(Base):
    """One candidate profile per user: the personal-information fields
    the form filler looks up (via the FIELD_ALIASES in the automation
    package) plus timestamps. Anything not modelled as a column lands
    in ``profile_extras`` as a key/value row."""

    __tablename__ = "profile_infos"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        unique=True, index=True, nullable=False,
    )
    full_name: Mapped[str] = mapped_column(String(255), default="",
                                           nullable=False)
    preferred_name: Mapped[str] = mapped_column(String(255), default="",
                                                nullable=False)
    email: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    phone_country_code: Mapped[str] = mapped_column(String(8), default="",
                                                    nullable=False)
    location: Mapped[str] = mapped_column(String(255), default="",
                                          nullable=False)
    linkedin: Mapped[str] = mapped_column(String(255), default="",
                                          nullable=False)
    github: Mapped[str] = mapped_column(String(255), default="",
                                        nullable=False)
    portfolio: Mapped[str] = mapped_column(String(255), default="",
                                           nullable=False)
    current_company: Mapped[str] = mapped_column(String(255), default="",
                                                 nullable=False)
    current_title: Mapped[str] = mapped_column(String(255), default="",
                                               nullable=False)
    years_of_experience: Mapped[str] = mapped_column(String(64), default="",
                                                     nullable=False)
    salary_expectation: Mapped[str] = mapped_column(String(64), default="",
                                                    nullable=False)
    notice_period: Mapped[str] = mapped_column(String(64), default="",
                                               nullable=False)
    work_authorization: Mapped[str] = mapped_column(String(255), default="",
                                                    nullable=False)
    sponsorship: Mapped[str] = mapped_column(String(64), default="",
                                             nullable=False)
    relocate: Mapped[str] = mapped_column(String(64), default="",
                                          nullable=False)
    gender: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    dob: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    nationality: Mapped[str] = mapped_column(String(64), default="",
                                             nullable=False)
    veteran_status: Mapped[str] = mapped_column(String(64), default="",
                                                nullable=False)
    disability_status: Mapped[str] = mapped_column(String(64), default="",
                                                   nullable=False)
    race_ethnicity: Mapped[str] = mapped_column(String(64), default="",
                                                nullable=False)
    cover_letter: Mapped[str] = mapped_column(Text, default="", nullable=False)
    summary: Mapped[str] = mapped_column(Text, default="", nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 onupdate=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    user: Mapped[User] = relationship(back_populates="profile_info")
    # NOTE: like the resume sections, the profile extras/section rows
    # are queried directly by user_id in app.db.repository.


class ProfileExtra(Base):
    """A profile key/value pair that has no dedicated column — kept as a
    structured row (never a JSON blob)."""

    __tablename__ = "profile_extras"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    key: Mapped[str] = mapped_column(String(255), nullable=False)
    value: Mapped[str] = mapped_column(Text, default="", nullable=False)


class _ProfileSectionRow(Base):
    """Abstract helper — NOT a table. Common columns of the profile
    section rows (all keyed by user, ordered by ``position``)."""

    __abstract__ = True

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class ProfileSkill(_ProfileSectionRow):
    __tablename__ = "profile_skills"

    name: Mapped[str] = mapped_column(String(255), nullable=False)


class ProfileEducation(_ProfileSectionRow):
    __tablename__ = "profile_educations"

    degree: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    institution: Mapped[str] = mapped_column(String(255), default="",
                                             nullable=False)
    year: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    grade: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class ProfileExperience(_ProfileSectionRow):
    __tablename__ = "profile_experiences"

    role: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    company: Mapped[str] = mapped_column(String(255), default="",
                                         nullable=False)
    duration: Mapped[str] = mapped_column(String(64), default="",
                                          nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)


class ProfileProject(_ProfileSectionRow):
    __tablename__ = "profile_projects"

    name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    technologies: Mapped[list["ProfileProjectTechnology"]] = relationship(
        back_populates="project", cascade="all, delete-orphan",
        order_by="ProfileProjectTechnology.position",
    )


class ProfileProjectTechnology(Base):
    __tablename__ = "profile_project_technologies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profile_projects.id", ondelete="CASCADE"),
        index=True, nullable=False,
    )
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    project: Mapped[ProfileProject] = relationship(
        back_populates="technologies")


class ProfileCertification(_ProfileSectionRow):
    __tablename__ = "profile_certifications"

    name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    issuer: Mapped[str] = mapped_column(String(255), default="",
                                        nullable=False)
    year: Mapped[str] = mapped_column(String(64), default="", nullable=False)


class ProfileAnswer(_ProfileSectionRow):
    """A saved application answer (the filler's ``application_answers``),
    one structured row per question."""

    __tablename__ = "profile_answers"

    question: Mapped[str] = mapped_column(String(255), nullable=False)
    answer: Mapped[str] = mapped_column(Text, default="", nullable=False)


# ---------------------------------------------------------------
# AI evaluations
# ---------------------------------------------------------------
class AIEvaluation(Base):
    """One Ollama eligibility evaluation (model decision + matching
    score), linked to the user and the application run that produced it.
    ``raw_result`` stays JSONB — it is a debug dump of a one-shot model
    answer, not user data."""

    __tablename__ = "ai_evaluations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=_uuid)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
        index=True, nullable=True,
    )
    # The 12-hex session id from the session store (not a FK: anonymous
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
    raw_result: Mapped[dict | None] = mapped_column(
        Text, nullable=True)  # serialised model answer (debug only)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=_utcnow,
                                                 server_default="now()",
                                                 nullable=False)

    user: Mapped[User | None] = relationship(back_populates="evaluations")


# ---------------------------------------------------------------
# Application history (DB mirror of the session store)
# ---------------------------------------------------------------
class ApplicationHistory(Base):
    """Persistent mirror of an application session, so run history
    survives backend restarts (live sessions stay in memory for the
    human-in-the-loop coordination). ``result`` and ``events`` are
    serialised-JSON text columns: they are machine-generated progress
    data, not user-authored structure."""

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
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    events: Mapped[str | None] = mapped_column(Text, nullable=True)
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
