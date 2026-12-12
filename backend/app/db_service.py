"""Data-access service on top of the ORM models.

Two layers of callers:

1. Router / auth code that already holds a SQLAlchemy session
   (``get_user_by_id`` etc. — plain functions taking ``db``).
2. Service functions used by storage.py, session_store.py and runner.py
   from arbitrary threads. These open their own short-lived session via
   ``app.database.get_session`` and are *failure-tolerant*: when Neon is
   down or DATABASE_URL is unset they log a warning and return ``None``
   instead of breaking a live application run.

Ownership: every per-user query filters by ``user_id`` — the routers
always pass the id taken from the verified JWT, never a client value.
"""

import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database import is_available, session_scope
from app.models import (
    AIEvaluation,
    ApplicationHistory,
    CandidateProfile,
    ExtractedResume,
    ResumeFile,
    User,
)

logger = logging.getLogger("db_service")


# ---------------------------------------------------------------
# Users (session-taking functions, used by the auth dependencies)
# ---------------------------------------------------------------
def get_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email.lower().strip()))


def get_user_by_id(db: Session, user_id: str | uuid.UUID) -> User | None:
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        return None
    return db.get(User, uid)


def create_user(db: Session, email: str, hashed_password: str,
                full_name: str | None = None) -> User:
    user = User(
        email=email.lower().strip(),
        hashed_password=hashed_password,
        full_name=full_name,
    )
    db.add(user)
    db.flush()
    return user


# ---------------------------------------------------------------
# Candidate profile
# ---------------------------------------------------------------
def upsert_profile(user_id: str | uuid.UUID, profile: dict) -> dict | None:
    """Store/replace the caller's candidate profile. Returns the stored
    document or None when the DB is unavailable."""
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(CandidateProfile)
                            .where(CandidateProfile.user_id == uid))
            if row is None:
                row = CandidateProfile(user_id=uid)
                db.add(row)
            row.profile = profile
            db.flush()
            return dict(row.profile)
    except Exception as exc:  # noqa: BLE001 — degrade gracefully
        logger.warning("upsert_profile failed: %s", exc)
        return None


def get_profile(user_id: str | uuid.UUID) -> dict | None:
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(CandidateProfile)
                            .where(CandidateProfile.user_id == uid))
            return dict(row.profile) if row else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_profile failed: %s", exc)
        return None


def get_profile_row(user_id: str | uuid.UUID) -> CandidateProfile | None:
    """The ORM row (detached) — used by the routers for timestamps."""
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(CandidateProfile)
                            .where(CandidateProfile.user_id == uid))
            if row is None:
                return None
            db.expunge(row)
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_profile_row failed: %s", exc)
        return None


# ---------------------------------------------------------------
# Resume PDF (BYTEA)
# ---------------------------------------------------------------
def save_resume_file(user_id: str | uuid.UUID, filename: str,
                     content: bytes,
                     content_type: str = "application/pdf") -> uuid.UUID | None:
    """Store the original PDF and mark it as the user's current one."""
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            # Only one current version at a time.
            db.execute(
                update(ResumeFile)
                .where(ResumeFile.user_id == uid, ResumeFile.is_current.is_(True))
                .values(is_current=False)
            )
            row = ResumeFile(
                user_id=uid,
                filename=filename,
                content_type=content_type,
                file_size=len(content),
                content=content,
                is_current=True,
            )
            db.add(row)
            db.flush()
            return row.id
    except Exception as exc:  # noqa: BLE001
        logger.warning("save_resume_file failed: %s", exc)
        return None


def get_current_resume_file(user_id: str | uuid.UUID) -> ResumeFile | None:
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(ResumeFile)
                            .where(ResumeFile.user_id == uid,
                                   ResumeFile.is_current.is_(True))
                            .order_by(ResumeFile.uploaded_at.desc()))
            if row is None:
                return None
            db.expunge(row)  # detach — content stays available
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_current_resume_file failed: %s", exc)
        return None


def list_resume_files(user_id: str | uuid.UUID) -> list[ResumeFile]:
    if not is_available():
        return []
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            rows = db.scalars(
                select(ResumeFile)
                .where(ResumeFile.user_id == uid)
                .order_by(ResumeFile.uploaded_at.desc())
            ).all()
            for row in rows:
                db.expunge(row)
            return list(rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("list_resume_files failed: %s", exc)
        return []


# ---------------------------------------------------------------
# Extracted resume (structured JSON)
# ---------------------------------------------------------------
def upsert_extracted_resume(user_id: str | uuid.UUID, resume: dict,
                            resume_file_id: uuid.UUID | None = None,
                            raw_text: str | None = None,
                            parse_status: str | None = None,
                            parse_error: str | None = None,
                            reset_parse: bool = False) -> dict | None:
    """Store the structured resume. CHANGED: also carries the raw PDF
    text and the outcome of the automatic parse (``parse_status``:
    manual | parsed | failed). ``reset_parse=True`` restores the
    defaults when the user deletes the current resume."""
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(ExtractedResume)
                            .where(ExtractedResume.user_id == uid))
            if row is None:
                row = ExtractedResume(user_id=uid)
                db.add(row)
            row.resume = resume
            if resume_file_id is not None:
                row.resume_file_id = resume_file_id
            if raw_text is not None:
                row.raw_text = raw_text
            if parse_status is not None:
                row.parse_status = parse_status
            if parse_error is not None:
                row.parse_error = parse_error
            if reset_parse:
                row.raw_text = ""
                row.parse_status = "manual"
                row.parse_error = None
            db.flush()
            return dict(row.resume)
    except Exception as exc:  # noqa: BLE001
        logger.warning("upsert_extracted_resume failed: %s", exc)
        return None


def get_extracted_resume(user_id: str | uuid.UUID) -> dict | None:
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(ExtractedResume)
                            .where(ExtractedResume.user_id == uid))
            return dict(row.resume) if row else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_extracted_resume failed: %s", exc)
        return None


def get_extracted_resume_row(user_id: str | uuid.UUID) -> ExtractedResume | None:
    """The ORM row (detached) — used by the routers for timestamps."""
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(ExtractedResume)
                            .where(ExtractedResume.user_id == uid))
            if row is None:
                return None
            db.expunge(row)
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_extracted_resume_row failed: %s", exc)
        return None


# ---------------------------------------------------------------
# AI evaluations
# ---------------------------------------------------------------
def record_evaluation(user_id: str | uuid.UUID | None, session_id: str | None,
                      job_url: str, model: str, result: dict | None) -> None:
    """Persist one eligibility evaluation. Never raises — a DB outage
    must not abort a running application."""
    if not is_available():
        return
    try:
        raw = dict(result) if isinstance(result, dict) else None
        eligible = raw.get("eligible") if raw else None
        if not isinstance(eligible, bool):
            eligible = None
        score = raw.get("matching_score") if raw else None
        if not isinstance(score, (int, float)):
            score = None
        else:
            score = int(score)
        with session_scope() as db:
            db.add(AIEvaluation(
                user_id=uuid.UUID(str(user_id)) if user_id else None,
                session_id=session_id,
                job_url=job_url,
                model=model,
                eligible=eligible,
                reason=raw.get("reason") if raw else None,
                matching_score=score,
                raw_result=raw,
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("record_evaluation failed: %s", exc)


def list_evaluations(user_id: str | uuid.UUID,
                     limit: int = 100) -> list[AIEvaluation]:
    if not is_available():
        return []
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            rows = db.scalars(
                select(AIEvaluation)
                .where(AIEvaluation.user_id == uid)
                .order_by(AIEvaluation.created_at.desc())
                .limit(limit)
            ).all()
            for row in rows:
                db.expunge(row)
            return list(rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("list_evaluations failed: %s", exc)
        return []


# ---------------------------------------------------------------
# Application history (DB mirror of the session store)
# ---------------------------------------------------------------
def upsert_application_history(session: dict) -> None:
    """Create/update the history row for one session dict (as produced by
    the SessionStore). Never raises."""
    if not is_available():
        return
    try:
        with session_scope() as db:
            sid = session["id"]
            uid = session.get("user_id")
            row = db.scalar(select(ApplicationHistory)
                            .where(ApplicationHistory.session_id == sid))
            if row is None:
                row = ApplicationHistory(
                    session_id=sid,
                    user_id=uuid.UUID(str(uid)) if uid else None,
                    job_url=session["url"],
                )
                db.add(row)
            row.status = session["status"]
            row.current_page = session.get("current_page")
            row.last_message = session.get("last_message")
            row.error = session.get("error")
            row.result = session.get("result")
            row.events = session.get("events") or []
    except Exception as exc:  # noqa: BLE001
        logger.warning("upsert_application_history failed: %s", exc)


def list_application_history(user_id: str | uuid.UUID,
                             limit: int = 100) -> list[ApplicationHistory]:
    if not is_available():
        return []
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            rows = db.scalars(
                select(ApplicationHistory)
                .where(ApplicationHistory.user_id == uid)
                .order_by(ApplicationHistory.created_at.desc())
                .limit(limit)
            ).all()
            for row in rows:
                db.expunge(row)
            return list(rows)
    except Exception as exc:  # noqa: BLE001
        logger.warning("list_application_history failed: %s", exc)
        return []


def get_application_history(user_id: str | uuid.UUID,
                            session_id: str) -> ApplicationHistory | None:
    if not is_available():
        return None
    try:
        with session_scope() as db:
            uid = uuid.UUID(str(user_id))
            row = db.scalar(select(ApplicationHistory)
                            .where(ApplicationHistory.user_id == uid,
                                   ApplicationHistory.session_id == session_id))
            if row is None:
                return None
            db.expunge(row)
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_application_history failed: %s", exc)
        return None
