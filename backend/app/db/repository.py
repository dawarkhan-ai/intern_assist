"""Data-access service on top of the ORM models.

Callers:

1. Router / auth code that already holds a SQLAlchemy session
   (``get_user_by_id`` etc. — plain functions taking ``db``).
2. Service functions used by storage.py, session_store.py and runner.py
   from arbitrary threads. These open their own short-lived session via
   ``app.db.engine.session_scope``.

CHANGED — structured storage: the candidate profile and the parsed
resume are no longer single JSON documents. They live in relational
tables (profile_infos / profile_skills / profile_educations / … and
resume_infos / resume_skills / …) and this module is the only place
that assembles or decomposes the dict shapes used by the API and the
form filler:

    profile dict (API/filler shape)              relational tables
    ─────────────────────────────────────        ─────────────────────
    personal_information.{...}            ⇄     profile_infos (+ profile_extras)
    education[], experience[], …          ⇄     profile_educations, …
    skills[]                              ⇄     profile_skills
    application_answers{q: a}             ⇄     profile_answers

    resume dict (API/filler shape)               resume tables
    personal_information.{...}            ⇄     resume_infos
    education[], experience[], …          ⇄     resume_educations, …

Personal-information keys that have no dedicated column are stored as
key/value rows in ``profile_extras`` — everything stays queryable,
nothing is dropped, and no JSON blob is used anywhere.
"""

import json
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.db.engine import is_available, session_scope
from app.db.models import (
    AIEvaluation,
    ApplicationHistory,
    ProfileAnswer,
    ProfileCertification,
    ProfileEducation,
    ProfileExperience,
    ProfileExtra,
    ProfileInfo,
    ProfileProject,
    ProfileProjectTechnology,
    ProfileSkill,
    ResumeCertification,
    ResumeEducation,
    ResumeExperience,
    ResumeFile,
    ResumeInfo,
    ResumeProject,
    ResumeProjectTechnology,
    ResumeSkill,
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
# Candidate profile — personal-information column mapping
# ---------------------------------------------------------------
# profile dict key → (ProfileInfo column, python type)
_PROFILE_INFO_COLUMNS = {
    "full_name": "full_name",
    "name": "full_name",
    "preferred_name": "preferred_name",
    "email": "email",
    "email_address": "email",
    "phone": "phone",
    "phone_number": "phone",
    "mobile": "phone",
    "phone_country_code": "phone_country_code",
    "location": "location",
    "address": "location",
    "city": "location",
    "linkedin": "linkedin",
    "linkedin_url": "linkedin",
    "github": "github",
    "github_url": "github",
    "portfolio": "portfolio",
    "website": "portfolio",
    "current_company": "current_company",
    "company": "current_company",
    "current_title": "current_title",
    "years_of_experience": "years_of_experience",
    "total_experience": "years_of_experience",
    "salary_expectation": "salary_expectation",
    "notice_period": "notice_period",
    "work_authorization": "work_authorization",
    "sponsorship": "sponsorship",
    "relocate": "relocate",
    "gender": "gender",
    "dob": "dob",
    "date_of_birth": "dob",
    "nationality": "nationality",
    "veteran_status": "veteran_status",
    "disability_status": "disability_status",
    "race_ethnicity": "race_ethnicity",
    "cover_letter": "cover_letter",
    "summary": "summary",
    "about": "summary",
}


def _as_text(value) -> str:
    """Scalar → string (lists/dicts become readable text rows)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _uuid_or_none(user_id) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(user_id))
    except (ValueError, TypeError, AttributeError):
        return None


def _personal_dict_from_info(info: ProfileInfo) -> dict:
    """ProfileInfo row → the personal_information dict (with the alias
    keys the filler expects, e.g. both ``phone`` and ``phone_number``)."""
    return {
        "full_name": info.full_name or "",
        "name": info.full_name or "",
        "preferred_name": info.preferred_name or "",
        "email": info.email or "",
        "phone": info.phone or "",
        "phone_number": info.phone or "",
        "phone_country_code": info.phone_country_code or "",
        "location": info.location or "",
        "linkedin": info.linkedin or "",
        "github": info.github or "",
        "portfolio": info.portfolio or "",
        "current_company": info.current_company or "",
        "current_title": info.current_title or "",
        "years_of_experience": info.years_of_experience or "",
        "salary_expectation": info.salary_expectation or "",
        "notice_period": info.notice_period or "",
        "work_authorization": info.work_authorization or "",
        "sponsorship": info.sponsorship or "",
        "relocate": info.relocate or "",
        "gender": info.gender or "",
        "dob": info.dob or "",
        "nationality": info.nationality or "",
        "veteran_status": info.veteran_status or "",
        "disability_status": info.disability_status or "",
        "race_ethnicity": info.race_ethnicity or "",
        "cover_letter": info.cover_letter or "",
        "summary": info.summary or "",
    }


def _write_profile_personal(db: Session, uid: uuid.UUID,
                            personal: dict) -> None:
    """personal_information dict → profile_infos row + profile_extras
    rows (for keys with no dedicated column). Only called when the
    payload actually contains personal_information — a PUT that omits
    the section must not wipe the stored extras."""
    info = db.scalar(select(ProfileInfo).where(ProfileInfo.user_id == uid))
    if info is None:
        info = ProfileInfo(user_id=uid)
        db.add(info)

    # 1. Clear the old extras, then write the known columns.
    db.execute(delete(ProfileExtra).where(ProfileExtra.user_id == uid))
    remaining = {}
    for key, value in personal.items():
        column = _PROFILE_INFO_COLUMNS.get(str(key).strip().lower())
        if column is None:
            text = _as_text(value)
            if text:
                remaining[str(key)] = text
            continue
        setattr(info, column, _as_text(value))
    for key, value in remaining.items():
        db.add(ProfileExtra(user_id=uid, key=key, value=value))
    db.flush()


def _write_sections(db, uid, model, rows: list[dict], build_row,
                    tech_model=None) -> None:
    """Replace one profile/resume section: delete old rows, insert the
    new ordered list. ``build_row(uid, position, item)`` returns a row.
    ``tech_model`` collects the item's ``technologies`` list into ordered
    child rows."""
    db.execute(delete(model).where(model.user_id == uid))
    project_ids: list[uuid.UUID] = []
    for position, item in enumerate(rows):
        if not isinstance(item, dict):
            item = {"name": str(item)}
        row = build_row(uid, position, item)
        db.add(row)
        db.flush()
        if tech_model is not None:
            project_ids.append((row.id, item))
    if tech_model is not None:
        for row_id, item in project_ids:
            techs = item.get("technologies") or []
            if isinstance(techs, str):
                techs = [t.strip() for t in techs.split(",") if t.strip()]
            for tpos, tech in enumerate(techs):
                if str(tech).strip():
                    db.add(tech_model(project_id=row_id, position=tpos,
                                      name=str(tech).strip()))
    db.flush()


def _project_row(model, uid, position, item):
    return model(user_id=uid, position=position,
                 name=_as_text(item.get("name")),
                 description=_as_text(item.get("description")))


def _write_profile_sections(db: Session, uid: uuid.UUID,
                            profile: dict) -> None:
    """education / experience / projects / skills / certifications /
    application_answers dicts → the structured profile_* tables."""
    skills = profile.get("skills")
    if isinstance(skills, list):
        db.execute(delete(ProfileSkill).where(ProfileSkill.user_id == uid))
        for position, item in enumerate(skills):
            name = item if isinstance(item, str) else _as_text(
                (item or {}).get("name"))
            if name.strip():
                db.add(ProfileSkill(user_id=uid, position=position,
                                    name=name.strip()))

    education = profile.get("education")
    if isinstance(education, list):
        _write_sections(
            db, uid, ProfileEducation, education,
            lambda u, p, item: ProfileEducation(
                user_id=u, position=p,
                degree=_as_text(item.get("degree") or item.get("institution")),
                institution=_as_text(item.get("institution")),
                year=_as_text(item.get("year")),
                grade=_as_text(item.get("grade") or item.get("gpa")),
            ),
        )

    experience = profile.get("experience")
    if isinstance(experience, list):
        _write_sections(
            db, uid, ProfileExperience, experience,
            lambda u, p, item: ProfileExperience(
                user_id=u, position=p,
                role=_as_text(item.get("role") or item.get("title")
                              or item.get("position")),
                company=_as_text(item.get("company") or item.get("employer")),
                duration=_as_text(item.get("duration")),
                description=_as_text(item.get("description")),
            ),
        )

    projects = profile.get("projects")
    if isinstance(projects, list):
        _write_sections(
            db, uid, ProfileProject, projects,
            lambda u, p, item: _project_row(ProfileProject, u, p, item),
            tech_model=ProfileProjectTechnology,
        )

    certifications = profile.get("certifications")
    if isinstance(certifications, list):
        _write_sections(
            db, uid, ProfileCertification, certifications,
            lambda u, p, item: ProfileCertification(
                user_id=u, position=p,
                name=_as_text(item.get("name")),
                issuer=_as_text(item.get("issuer")),
                year=_as_text(item.get("year")),
            ),
        )

    answers = profile.get("application_answers")
    # Only replace when the payload carries the section — a PUT that
    # omits application_answers must not silently wipe the user's saved
    # answers (partial-update semantics match the other sections).
    if "application_answers" in profile and isinstance(answers, dict):
        db.execute(delete(ProfileAnswer).where(ProfileAnswer.user_id == uid))
        for question, answer in answers.items():
            db.add(ProfileAnswer(
                user_id=uid,
                question=str(question).strip(),
                answer=_as_text(answer),
            ))
    db.flush()


# ---------------------------------------------------------------
# Candidate profile — assemble / store (API + filler dict shape)
# ---------------------------------------------------------------
def profile_as_dict(user_id: str | uuid.UUID) -> dict | None:
    """The user's profile in the classic dict shape, assembled from the
    structured tables. None when the user has no profile yet."""
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
            info = db.scalar(select(ProfileInfo)
                             .where(ProfileInfo.user_id == uid))
            if info is None:
                return None
            personal = _personal_dict_from_info(info)
            extras = db.scalars(select(ProfileExtra)
                                .where(ProfileExtra.user_id == uid)).all()
            for extra in extras:
                personal[extra.key] = extra.value

            skills = [s.name for s in db.scalars(
                select(ProfileSkill).where(ProfileSkill.user_id == uid)
                .order_by(ProfileSkill.position)).all()]

            education = [dict(
                degree=e.degree, institution=e.institution,
                year=e.year, grade=e.grade,
            ) for e in db.scalars(
                select(ProfileEducation).where(ProfileEducation.user_id == uid)
                .order_by(ProfileEducation.position)).all()]

            experience = [dict(
                role=e.role, company=e.company, duration=e.duration,
                description=e.description,
            ) for e in db.scalars(
                select(ProfileExperience).where(ProfileExperience.user_id == uid)
                .order_by(ProfileExperience.position)).all()]

            projects = []
            for p in db.scalars(
                    select(ProfileProject)
                    .where(ProfileProject.user_id == uid)
                    .order_by(ProfileProject.position)).all():
                techs = [t.name for t in db.scalars(
                    select(ProfileProjectTechnology)
                    .where(ProfileProjectTechnology.project_id == p.id)
                    .order_by(ProfileProjectTechnology.position)).all()]
                projects.append(dict(name=p.name, description=p.description,
                                     technologies=techs))

            certifications = [dict(
                name=c.name, issuer=c.issuer, year=c.year,
            ) for c in db.scalars(
                select(ProfileCertification)
                .where(ProfileCertification.user_id == uid)
                .order_by(ProfileCertification.position)).all()]

            answers = {a.question: a.answer for a in db.scalars(
                select(ProfileAnswer).where(ProfileAnswer.user_id == uid)
                .order_by(ProfileAnswer.question)).all()}

            return {
                "personal_information": personal,
                "skills": skills,
                "education": education,
                "experience": experience,
                "projects": projects,
                "certifications": certifications,
                "application_answers": answers,
            }
    except Exception as exc:  # noqa: BLE001 — service call from any thread
        logger.warning("profile_as_dict failed: %s", exc)
        return None


def store_profile(user_id: str | uuid.UUID, profile: dict) -> dict | None:
    """Store/replace the caller's profile: the dict is decomposed into
    the structured profile_* tables. Returns the assembled document or
    None when the DB write failed."""
    uid = _uuid_or_none(user_id)
    if uid is None or not isinstance(profile, dict):
        return None
    try:
        with session_scope() as db:
            personal = profile.get("personal_information")
            if isinstance(personal, dict):
                _write_profile_personal(db, uid, personal)
            _write_profile_sections(db, uid, profile)
        return profile_as_dict(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("store_profile failed: %s", exc)
        return None


def get_profile_row(user_id: str | uuid.UUID) -> ProfileInfo | None:
    """The profile_infos row (detached) — used by the router for the
    ``updated_at`` timestamp."""
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
            row = db.scalar(select(ProfileInfo)
                            .where(ProfileInfo.user_id == uid))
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
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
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
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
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
    uid = _uuid_or_none(user_id)
    if uid is None:
        return []
    try:
        with session_scope() as db:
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
# Parsed resume — structured storage
# ---------------------------------------------------------------
def _resume_personal_dict(info: ResumeInfo) -> dict:
    return {
        "full_name": info.full_name or "",
        "name": info.full_name or "",
        "email": info.email or "",
        "phone": info.phone or "",
        "phone_number": info.phone or "",
        "location": info.location or "",
        "linkedin": info.linkedin or "",
        "github": info.github or "",
        "portfolio": info.portfolio or "",
    }


def store_resume(user_id: str | uuid.UUID,
                 resume: dict,
                 resume_file_id: uuid.UUID | None = None,
                 raw_text: str | None = None,
                 parse_status: str | None = None,
                 parse_error: str | None = None,
                 reset_parse: bool = False) -> dict | None:
    """Store the structured resume into the resume_* tables (replacing
    the previous rows). Returns the assembled resume dict, or None on a
    DB failure."""
    uid = _uuid_or_none(user_id)
    if uid is None or not isinstance(resume, dict):
        return None
    try:
        with session_scope() as db:
            info = db.scalar(select(ResumeInfo)
                             .where(ResumeInfo.user_id == uid))
            if info is None:
                info = ResumeInfo(user_id=uid)
                db.add(info)
            if resume_file_id is not None:
                info.resume_file_id = resume_file_id
            if reset_parse:
                info.raw_text = ""
                info.parse_status = "manual"
                info.parse_error = None
            else:
                if raw_text is not None:
                    info.raw_text = raw_text
                if parse_status is not None:
                    info.parse_status = parse_status
                if parse_error is not None:
                    info.parse_error = parse_error

            personal = resume.get("personal_information")
            if not isinstance(personal, dict):
                personal = {}
            info.full_name = _as_text(
                personal.get("full_name") or personal.get("name"))
            info.email = _as_text(personal.get("email"))
            info.phone = _as_text(personal.get("phone")
                                  or personal.get("phone_number"))
            info.location = _as_text(personal.get("location"))
            info.linkedin = _as_text(personal.get("linkedin"))
            info.github = _as_text(personal.get("github"))
            info.portfolio = _as_text(personal.get("portfolio"))
            info.summary = _as_text(resume.get("summary"))

            # Replace all section rows.
            db.execute(delete(ResumeSkill).where(ResumeSkill.user_id == uid))
            skills = resume.get("skills")
            if isinstance(skills, list):
                for position, item in enumerate(skills):
                    name = item if isinstance(item, str) else _as_text(
                        (item or {}).get("name"))
                    if name.strip():
                        db.add(ResumeSkill(user_id=uid, position=position,
                                           name=name.strip()))

            education = resume.get("education")
            db.execute(delete(ResumeEducation)
                       .where(ResumeEducation.user_id == uid))
            if isinstance(education, list):
                for position, item in enumerate(education):
                    if not isinstance(item, dict):
                        continue
                    db.add(ResumeEducation(
                        user_id=uid, position=position,
                        degree=_as_text(item.get("degree")),
                        institution=_as_text(item.get("institution")),
                        year=_as_text(item.get("year")),
                        grade=_as_text(item.get("grade")),
                    ))

            experience = resume.get("experience")
            db.execute(delete(ResumeExperience)
                       .where(ResumeExperience.user_id == uid))
            if isinstance(experience, list):
                for position, item in enumerate(experience):
                    if not isinstance(item, dict):
                        continue
                    db.add(ResumeExperience(
                        user_id=uid, position=position,
                        role=_as_text(item.get("role")),
                        company=_as_text(item.get("company")),
                        duration=_as_text(item.get("duration")),
                        description=_as_text(item.get("description")),
                    ))

            project_ids: list[uuid.UUID] = []
            db.execute(delete(ResumeProject)
                       .where(ResumeProject.user_id == uid))
            projects = resume.get("projects")
            if isinstance(projects, list):
                for position, item in enumerate(projects):
                    if not isinstance(item, dict):
                        continue
                    row = _project_row(ResumeProject, uid, position, item)
                    db.add(row)
                    db.flush()
                    project_ids.append(row.id)
            if project_ids:
                db.execute(delete(ResumeProjectTechnology).where(
                    ResumeProjectTechnology.project_id.in_(project_ids)))
            for row_id, item in zip(
                    project_ids,
                    [p for p in projects if isinstance(p, dict)]
                    if isinstance(projects, list) else []):
                techs = item.get("technologies") or []
                if isinstance(techs, str):
                    techs = [t.strip() for t in techs.split(",") if t.strip()]
                for tpos, tech in enumerate(techs):
                    if str(tech).strip():
                        db.add(ResumeProjectTechnology(
                            project_id=row_id, position=tpos,
                            name=str(tech).strip()))

            certifications = resume.get("certifications")
            db.execute(delete(ResumeCertification)
                       .where(ResumeCertification.user_id == uid))
            if isinstance(certifications, list):
                for position, item in enumerate(certifications):
                    if not isinstance(item, dict):
                        continue
                    db.add(ResumeCertification(
                        user_id=uid, position=position,
                        name=_as_text(item.get("name")),
                        issuer=_as_text(item.get("issuer")),
                        year=_as_text(item.get("year")),
                    ))
            db.flush()
        return resume_as_dict(user_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("store_resume failed: %s", exc)
        return None


def resume_as_dict(user_id: str | uuid.UUID) -> dict | None:
    """The user's resume in the classic dict shape, assembled from the
    resume_* tables. None when the user has no parsed resume yet."""
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
            info = db.scalar(select(ResumeInfo)
                             .where(ResumeInfo.user_id == uid))
            if info is None:
                return None
            education = [dict(
                degree=e.degree, institution=e.institution,
                year=e.year, grade=e.grade,
            ) for e in db.scalars(
                select(ResumeEducation).where(ResumeEducation.user_id == uid)
                .order_by(ResumeEducation.position)).all()]
            experience = [dict(
                role=e.role, company=e.company, duration=e.duration,
                description=e.description,
            ) for e in db.scalars(
                select(ResumeExperience).where(ResumeExperience.user_id == uid)
                .order_by(ResumeExperience.position)).all()]
            projects = []
            for p in db.scalars(
                    select(ResumeProject)
                    .where(ResumeProject.user_id == uid)
                    .order_by(ResumeProject.position)).all():
                techs = [t.name for t in db.scalars(
                    select(ResumeProjectTechnology)
                    .where(ResumeProjectTechnology.project_id == p.id)
                    .order_by(ResumeProjectTechnology.position)).all()]
                projects.append(dict(name=p.name, description=p.description,
                                     technologies=techs))
            return {
                "personal_information": _resume_personal_dict(info),
                "summary": info.summary or "",
                "skills": [s.name for s in db.scalars(
                    select(ResumeSkill).where(ResumeSkill.user_id == uid)
                    .order_by(ResumeSkill.position)).all()],
                "education": education,
                "experience": experience,
                "projects": projects,
                "certifications": [dict(
                    name=c.name, issuer=c.issuer, year=c.year,
                ) for c in db.scalars(
                    select(ResumeCertification)
                    .where(ResumeCertification.user_id == uid)
                    .order_by(ResumeCertification.position)).all()],
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning("resume_as_dict failed: %s", exc)
        return None


def get_resume_info_row(user_id: str | uuid.UUID) -> ResumeInfo | None:
    """The resume_infos row (detached) — used by the router for the
    parse metadata (raw_text, parse_status, extracted_at)."""
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
            row = db.scalar(select(ResumeInfo)
                            .where(ResumeInfo.user_id == uid))
            if row is None:
                return None
            db.expunge(row)
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_resume_info_row failed: %s", exc)
        return None


# ---------------------------------------------------------------
# AI evaluations
# ---------------------------------------------------------------
def record_evaluation(user_id: str | uuid.UUID | None, session_id: str | None,
                      job_url: str, model: str, result: dict | None) -> None:
    """Persist one eligibility evaluation. Never raises — a DB hiccup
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
        uid = _uuid_or_none(user_id) if user_id else None
        with session_scope() as db:
            db.add(AIEvaluation(
                user_id=uid,
                session_id=session_id,
                job_url=job_url,
                model=model,
                eligible=eligible,
                reason=raw.get("reason") if raw else None,
                matching_score=score,
                raw_result=(json.dumps(raw, ensure_ascii=False)
                            if raw else None),
            ))
    except Exception as exc:  # noqa: BLE001
        logger.warning("record_evaluation failed: %s", exc)


def list_evaluations(user_id: str | uuid.UUID,
                     limit: int = 100) -> list[AIEvaluation]:
    uid = _uuid_or_none(user_id)
    if uid is None:
        return []
    try:
        with session_scope() as db:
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
    """Create/update the history row for one session dict (as produced
    by the SessionStore). Never raises."""
    if not is_available():
        return
    try:
        sid = session["id"]
        uid = session.get("user_id")
        with session_scope() as db:
            row = db.scalar(select(ApplicationHistory)
                            .where(ApplicationHistory.session_id == sid))
            if row is None:
                row = ApplicationHistory(
                    session_id=sid,
                    user_id=_uuid_or_none(uid) if uid else None,
                    job_url=session["url"],
                )
                db.add(row)
            row.status = session["status"]
            row.current_page = session.get("current_page")
            row.last_message = session.get("last_message")
            row.error = session.get("error")
            result = session.get("result")
            row.result = (json.dumps(result, ensure_ascii=False)
                          if isinstance(result, dict) else None)
            events = session.get("events")
            row.events = (json.dumps(events, ensure_ascii=False)
                          if isinstance(events, list) else None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("upsert_application_history failed: %s", exc)


def get_application_history_row(session_id: str) -> ApplicationHistory | None:
    """One history row by session id (any owner — the router enforces
    ownership with the returned row's user_id)."""
    try:
        with session_scope() as db:
            row = db.scalar(select(ApplicationHistory)
                            .where(ApplicationHistory.session_id
                                   == session_id))
            if row is None:
                return None
            db.expunge(row)
            return row
    except Exception as exc:  # noqa: BLE001
        logger.warning("get_application_history_row failed: %s", exc)
        return None


def list_application_history(user_id: str | uuid.UUID,
                             limit: int = 100) -> list[ApplicationHistory]:
    uid = _uuid_or_none(user_id)
    if uid is None:
        return []
    try:
        with session_scope() as db:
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
    uid = _uuid_or_none(user_id)
    if uid is None:
        return None
    try:
        with session_scope() as db:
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


def fail_stale_history_sessions() -> int:
    """Mark every NON-terminal mirrored session as failed; called once at
    backend startup.

    A backend restart kills all worker threads and browsers, but the
    history mirror keeps the last live status ('running',
    'awaiting_manual_action', …) forever. The API then serves those rows
    read-only via GET /applications/{id} — the UI polls a zombie run that
    never finishes and resume/cancel answer 404. Returns how many rows
    were swept. Never raises."""
    if not is_available():
        return 0
    non_terminal = ("pending", "queued", "running", "awaiting_manual_action")
    swept = 0
    try:
        with session_scope() as db:
            rows = db.scalars(
                select(ApplicationHistory)
                .where(ApplicationHistory.status.in_(non_terminal))
            ).all()
            now = datetime.now(timezone.utc)
            for row in rows:
                row.status = "failed"
                row.error = ("Backend restarted while this run was in "
                             "progress — the run was interrupted.")
                row.last_message = (
                    "Run interrupted by a backend restart. "
                    "Start it again from the queue.")
                row.updated_at = now
                swept += 1
    except Exception as exc:  # noqa: BLE001 — startup must not die on this
        logger.warning("fail_stale_history_sessions failed: %s", exc)
        return 0
    return swept


def history_row_to_session(row: ApplicationHistory) -> dict:
    """History row → the session dict shape used by the API, so a
    session that is no longer in memory (backend restart) can still be
    served read-only from the database."""
    try:
        result = json.loads(row.result) if row.result else None
    except json.JSONDecodeError:
        result = None
    try:
        events = json.loads(row.events) if row.events else []
    except json.JSONDecodeError:
        events = []
    return {
        "id": row.session_id,
        "url": row.job_url,
        "user_id": str(row.user_id) if row.user_id else None,
        "status": row.status,
        "current_page": row.current_page,
        "last_message": row.last_message,
        "error": row.error,
        "result": result,
        "created_at": row.created_at.isoformat(timespec="seconds")
                      if row.created_at else None,
        "updated_at": row.updated_at.isoformat(timespec="seconds")
                      if row.updated_at else None,
        "events": events,
        "archived": True,  # read-only mirror — no live browser attached
    }
