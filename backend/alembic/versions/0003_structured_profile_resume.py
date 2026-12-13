"""structured profile and resume tables (no JSON dumps)

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12

CHANGED: the candidate profile and the parsed resume are now stored in
proper relational tables instead of a single JSONB column each:

    profile_infos / profile_extras / profile_skills /
    profile_educations / profile_experiences / profile_projects /
    profile_project_technologies / profile_certifications /
    profile_answers
    resume_infos / resume_skills / resume_educations /
    resume_experiences / resume_projects /
    resume_project_technologies / resume_certifications

Existing JSONB documents in ``candidate_profiles`` and
``extracted_resumes`` are migrated row by row, then those tables are
dropped.
"""

import json
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


PROFILE_INFO_COLUMNS = {
    "full_name": "full_name", "name": "full_name",
    "preferred_name": "preferred_name",
    "email": "email", "email_address": "email",
    "phone": "phone", "phone_number": "phone", "mobile": "phone",
    "phone_country_code": "phone_country_code",
    "location": "location", "address": "location", "city": "location",
    "linkedin": "linkedin", "linkedin_url": "linkedin",
    "github": "github", "github_url": "github",
    "portfolio": "portfolio", "website": "portfolio",
    "current_company": "current_company", "company": "current_company",
    "current_title": "current_title",
    "years_of_experience": "years_of_experience",
    "total_experience": "years_of_experience",
    "salary_expectation": "salary_expectation",
    "notice_period": "notice_period",
    "work_authorization": "work_authorization",
    "sponsorship": "sponsorship", "relocate": "relocate",
    "gender": "gender", "dob": "dob", "date_of_birth": "dob",
    "nationality": "nationality", "veteran_status": "veteran_status",
    "disability_status": "disability_status",
    "race_ethnicity": "race_ethnicity",
    "cover_letter": "cover_letter", "summary": "summary", "about": "summary",
}


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _insert(conn, table, rows):
    """Row dicts → parameterised INSERT (columns taken from the keys)."""
    for row in rows or []:
        columns = list(row.keys())
        col_sql = ", ".join(columns)
        param_sql = ", ".join(f":{c}" for c in columns)
        conn.execute(
            sa.text(f"INSERT INTO {table} ({col_sql}) VALUES ({param_sql})"),
            row,
        )


def _migrate_profiles(conn) -> None:
    """candidate_profiles.profile (JSONB) → profile_* rows."""
    results = conn.execute(sa.text(
        "SELECT user_id, profile, updated_at FROM candidate_profiles"))
    for user_id, profile, updated_at in results:
        if not isinstance(profile, dict):
            continue
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(
            str(user_id))
        stamp = updated_at or _utcnow()
        personal = profile.get("personal_information")
        if not isinstance(personal, dict):
            personal = {}
        info_values = {}
        extras = []
        for key, value in personal.items():
            column = PROFILE_INFO_COLUMNS.get(str(key).strip().lower())
            text = _as_text(value)
            if column is None:
                if text:
                    extras.append({"id": _new_uuid(), "user_id": uid,
                                   "key": str(key), "value": text})
                continue
            info_values[column] = text
        conn.execute(sa.text(
            "INSERT INTO profile_infos (id, user_id, full_name, "
            "preferred_name, email, phone, phone_country_code, location, "
            "linkedin, github, portfolio, current_company, current_title, "
            "years_of_experience, salary_expectation, notice_period, "
            "work_authorization, sponsorship, relocate, gender, dob, "
            "nationality, veteran_status, disability_status, "
            "race_ethnicity, cover_letter, summary, updated_at) "
            "VALUES (:id, :user_id, :full_name, :preferred_name, :email, "
            ":phone, :phone_country_code, :location, :linkedin, :github, "
            ":portfolio, :current_company, :current_title, "
            ":years_of_experience, :salary_expectation, :notice_period, "
            ":work_authorization, :sponsorship, :relocate, :gender, :dob, "
            ":nationality, :veteran_status, :disability_status, "
            ":race_ethnicity, :cover_letter, :summary, :updated_at)"),
            {"id": _new_uuid(), "user_id": uid,
             "updated_at": stamp,
             **{c: info_values.get(c, "") for c in PROFILE_INFO_COLUMNS.values()}})
        _insert(conn, "profile_extras", extras)

        for position, name in enumerate(profile.get("skills") or []):
            if isinstance(name, dict):
                name = name.get("name")
            if str(name or "").strip():
                _insert(conn, "profile_skills", [{
                    "id": _new_uuid(), "user_id": uid,
                    "position": position, "name": str(name).strip()}])

        for position, item in enumerate(profile.get("education") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "profile_educations", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "degree": _as_text(item.get("degree")),
                "institution": _as_text(item.get("institution")),
                "year": _as_text(item.get("year")),
                "grade": _as_text(item.get("grade") or item.get("gpa"))}])

        for position, item in enumerate(profile.get("experience") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "profile_experiences", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "role": _as_text(item.get("role") or item.get("title")
                                 or item.get("position")),
                "company": _as_text(item.get("company")
                                    or item.get("employer")),
                "duration": _as_text(item.get("duration")),
                "description": _as_text(item.get("description"))}])

        for position, item in enumerate(profile.get("projects") or []):
            if not isinstance(item, dict):
                continue
            pid = _new_uuid()
            _insert(conn, "profile_projects", [{
                "id": pid, "user_id": uid, "position": position,
                "name": _as_text(item.get("name")),
                "description": _as_text(item.get("description"))}])
            techs = item.get("technologies") or []
            if isinstance(techs, str):
                techs = [t.strip() for t in techs.split(",") if t.strip()]
            for tpos, tech in enumerate(techs):
                if str(tech).strip():
                    _insert(conn, "profile_project_technologies", [{
                        "id": _new_uuid(), "project_id": pid,
                        "position": tpos, "name": str(tech).strip()}])

        for position, item in enumerate(profile.get("certifications") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "profile_certifications", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "name": _as_text(item.get("name")),
                "issuer": _as_text(item.get("issuer")),
                "year": _as_text(item.get("year"))}])

        answers = profile.get("application_answers")
        if isinstance(answers, dict):
            for question, answer in answers.items():
                _insert(conn, "profile_answers", [{
                    "id": _new_uuid(), "user_id": uid, "position": 0,
                    "question": str(question).strip(),
                    "answer": _as_text(answer)}])


def _migrate_resumes(conn) -> None:
    """extracted_resumes (JSONB + parse columns) → resume_* rows."""
    results = conn.execute(sa.text(
        "SELECT user_id, resume_file_id, resume, raw_text, parse_status, "
        "parse_error, extracted_at FROM extracted_resumes"))
    for (user_id, resume_file_id, resume, raw_text, parse_status,
         parse_error, extracted_at) in results:
        uid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(
            str(user_id))
        if not isinstance(resume, dict):
            resume = {}
        stamp = extracted_at or _utcnow()
        personal = resume.get("personal_information")
        if not isinstance(personal, dict):
            personal = {}
        conn.execute(sa.text(
            "INSERT INTO resume_infos (id, user_id, resume_file_id, "
            "full_name, email, phone, location, linkedin, github, "
            "portfolio, summary, raw_text, parse_status, parse_error, "
            "extracted_at) VALUES (:id, :user_id, :resume_file_id, "
            ":full_name, :email, :phone, :location, :linkedin, :github, "
            ":portfolio, :summary, :raw_text, :parse_status, "
            ":parse_error, :extracted_at)"),
            {
                "id": _new_uuid(), "user_id": uid,
                "resume_file_id": resume_file_id,
                "full_name": _as_text(personal.get("full_name")
                                      or personal.get("name")),
                "email": _as_text(personal.get("email")),
                "phone": _as_text(personal.get("phone")
                                  or personal.get("phone_number")),
                "location": _as_text(personal.get("location")),
                "linkedin": _as_text(personal.get("linkedin")),
                "github": _as_text(personal.get("github")),
                "portfolio": _as_text(personal.get("portfolio")),
                "summary": _as_text(resume.get("summary")),
                "raw_text": raw_text or "",
                "parse_status": parse_status or "manual",
                "parse_error": parse_error,
                "extracted_at": stamp,
            })

        for position, name in enumerate(resume.get("skills") or []):
            if isinstance(name, dict):
                name = name.get("name")
            if str(name or "").strip():
                _insert(conn, "resume_skills", [{
                    "id": _new_uuid(), "user_id": uid,
                    "position": position, "name": str(name).strip()}])

        for position, item in enumerate(resume.get("education") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "resume_educations", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "degree": _as_text(item.get("degree")),
                "institution": _as_text(item.get("institution")),
                "year": _as_text(item.get("year")),
                "grade": _as_text(item.get("grade"))}])

        for position, item in enumerate(resume.get("experience") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "resume_experiences", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "role": _as_text(item.get("role")),
                "company": _as_text(item.get("company")),
                "duration": _as_text(item.get("duration")),
                "description": _as_text(item.get("description"))}])

        for position, item in enumerate(resume.get("projects") or []):
            if not isinstance(item, dict):
                continue
            pid = _new_uuid()
            _insert(conn, "resume_projects", [{
                "id": pid, "user_id": uid, "position": position,
                "name": _as_text(item.get("name")),
                "description": _as_text(item.get("description"))}])
            techs = item.get("technologies") or []
            if isinstance(techs, str):
                techs = [t.strip() for t in techs.split(",") if t.strip()]
            for tpos, tech in enumerate(techs):
                if str(tech).strip():
                    _insert(conn, "resume_project_technologies", [{
                        "id": _new_uuid(), "project_id": pid,
                        "position": tpos, "name": str(tech).strip()}])

        for position, item in enumerate(resume.get("certifications") or []):
            if not isinstance(item, dict):
                continue
            _insert(conn, "resume_certifications", [{
                "id": _new_uuid(), "user_id": uid, "position": position,
                "name": _as_text(item.get("name")),
                "issuer": _as_text(item.get("issuer")),
                "year": _as_text(item.get("year"))}])


def upgrade() -> None:
    # --- resume tables ---
    op.create_table(
        "resume_infos",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("resume_file_id", sa.Uuid(), nullable=True),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(64), nullable=False),
        sa.Column("location", sa.String(255), nullable=False),
        sa.Column("linkedin", sa.String(255), nullable=False),
        sa.Column("github", sa.String(255), nullable=False),
        sa.Column("portfolio", sa.String(255), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("parse_status", sa.String(20), nullable=False),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column("extracted_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resume_file_id"], ["resumes.id"],
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_resume_infos_user_id"), "resume_infos",
                    ["user_id"], unique=True)

    resume_sections = [
        ("resume_skills", [sa.Column("name", sa.String(255), nullable=False)]),
        ("resume_educations", [
            sa.Column("degree", sa.String(255), nullable=False),
            sa.Column("institution", sa.String(255), nullable=False),
            sa.Column("year", sa.String(64), nullable=False),
            sa.Column("grade", sa.String(64), nullable=False)]),
        ("resume_experiences", [
            sa.Column("role", sa.String(255), nullable=False),
            sa.Column("company", sa.String(255), nullable=False),
            sa.Column("duration", sa.String(64), nullable=False),
            sa.Column("description", sa.Text(), nullable=False)]),
        ("resume_projects", [
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False)]),
        ("resume_certifications", [
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("issuer", sa.String(255), nullable=False),
            sa.Column("year", sa.String(64), nullable=False)]),
    ]
    for table, extra in resume_sections:
        columns = [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            *extra,
            sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                    ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        ]
        op.create_table(table, *columns)
        op.create_index(op.f(f"ix_{table}_user_id"), table, ["user_id"])

    op.create_table(
        "resume_project_technologies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["resume_projects.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_resume_project_technologies_project_id"),
                    "resume_project_technologies", ["project_id"])

    # --- profile tables ---
    op.create_table(
        "profile_infos",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.String(255), nullable=False),
        sa.Column("preferred_name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(64), nullable=False),
        sa.Column("phone_country_code", sa.String(8), nullable=False),
        sa.Column("location", sa.String(255), nullable=False),
        sa.Column("linkedin", sa.String(255), nullable=False),
        sa.Column("github", sa.String(255), nullable=False),
        sa.Column("portfolio", sa.String(255), nullable=False),
        sa.Column("current_company", sa.String(255), nullable=False),
        sa.Column("current_title", sa.String(255), nullable=False),
        sa.Column("years_of_experience", sa.String(64), nullable=False),
        sa.Column("salary_expectation", sa.String(64), nullable=False),
        sa.Column("notice_period", sa.String(64), nullable=False),
        sa.Column("work_authorization", sa.String(255), nullable=False),
        sa.Column("sponsorship", sa.String(64), nullable=False),
        sa.Column("relocate", sa.String(64), nullable=False),
        sa.Column("gender", sa.String(64), nullable=False),
        sa.Column("dob", sa.String(64), nullable=False),
        sa.Column("nationality", sa.String(64), nullable=False),
        sa.Column("veteran_status", sa.String(64), nullable=False),
        sa.Column("disability_status", sa.String(64), nullable=False),
        sa.Column("race_ethnicity", sa.String(64), nullable=False),
        sa.Column("cover_letter", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_profile_infos_user_id"), "profile_infos",
                    ["user_id"], unique=True)

    op.create_table(
        "profile_extras",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_profile_extras_user_id"), "profile_extras",
                    ["user_id"])

    profile_sections = [
        ("profile_skills", [sa.Column("name", sa.String(255),
                                      nullable=False)]),
        ("profile_educations", [
            sa.Column("degree", sa.String(255), nullable=False),
            sa.Column("institution", sa.String(255), nullable=False),
            sa.Column("year", sa.String(64), nullable=False),
            sa.Column("grade", sa.String(64), nullable=False)]),
        ("profile_experiences", [
            sa.Column("role", sa.String(255), nullable=False),
            sa.Column("company", sa.String(255), nullable=False),
            sa.Column("duration", sa.String(64), nullable=False),
            sa.Column("description", sa.Text(), nullable=False)]),
        ("profile_projects", [
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False)]),
        ("profile_certifications", [
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("issuer", sa.String(255), nullable=False),
            sa.Column("year", sa.String(64), nullable=False)]),
        ("profile_answers", [
            sa.Column("question", sa.String(255), nullable=False),
            sa.Column("answer", sa.Text(), nullable=False)]),
    ]
    for table, extra in profile_sections:
        columns = [
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("user_id", sa.Uuid(), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False),
            *extra,
            sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                    ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        ]
        op.create_table(table, *columns)
        op.create_index(op.f(f"ix_{table}_user_id"), table, ["user_id"])

    op.create_table(
        "profile_project_technologies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["profile_projects.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_profile_project_technologies_project_id"),
                    "profile_project_technologies", ["project_id"])

    # --- migrate existing JSONB documents into the new tables ---
    conn = op.get_bind()
    _migrate_profiles(conn)
    _migrate_resumes(conn)

    # --- drop the old JSON storage ---
    op.drop_index(op.f("ix_candidate_profiles_user_id"),
                  table_name="candidate_profiles")
    op.drop_table("candidate_profiles")
    op.drop_index(op.f("ix_extracted_resumes_user_id"),
                  table_name="extracted_resumes")
    op.drop_table("extracted_resumes")

    # ai_evaluations.raw_result and application_history.result/events
    # become serialised-JSON text columns (they are machine-generated
    # progress/debug data, not user-authored structure).
    op.alter_column("ai_evaluations", "raw_result",
                    type_=sa.Text(),
                    postgresql_using="raw_result::text")
    op.alter_column("application_history", "result",
                    type_=sa.Text(),
                    postgresql_using="result::text")
    op.alter_column("application_history", "events",
                    type_=sa.Text(),
                    postgresql_using="events::text")


def downgrade() -> None:
    # Recreate the JSON tables empty (data restore from backup only).
    op.alter_column("application_history", "events",
                    type_=postgresql_JSONB(),
                    postgresql_using="events::jsonb")
    op.alter_column("application_history", "result",
                    type_=postgresql_JSONB(),
                    postgresql_using="result::jsonb")
    op.alter_column("ai_evaluations", "raw_result",
                    type_=postgresql_JSONB(),
                    postgresql_using="raw_result::jsonb")

    for table in ["profile_project_technologies", "profile_answers",
                  "profile_certifications", "profile_projects",
                  "profile_experiences", "profile_educations",
                  "profile_skills", "profile_extras", "profile_infos",
                  "resume_project_technologies", "resume_certifications",
                  "resume_projects", "resume_experiences",
                  "resume_educations", "resume_skills", "resume_infos"]:
        op.drop_table(table)

    op.create_table(
        "candidate_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("profile", postgresql_JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_candidate_profiles_user_id"),
                    "candidate_profiles", ["user_id"], unique=True)

    op.create_table(
        "extracted_resumes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("resume_file_id", sa.Uuid(), nullable=True),
        sa.Column("resume", postgresql_JSONB(), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("parse_status", sa.String(20), nullable=False),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column("extracted_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["resume_file_id"], ["resumes.id"],
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_extracted_resumes_user_id"),
                    "extracted_resumes", ["user_id"], unique=True)


def postgresql_JSONB():
    from sqlalchemy.dialects import postgresql
    return postgresql.JSONB(astext_type=sa.Text())
