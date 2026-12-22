"""drop parsed resume tables

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23

Removes the parsed resume storage tables (resume_infos, resume_skills,
resume_educations, resume_experiences, resume_projects,
resume_project_technologies, resume_certifications). Only the original
resume PDF (resumes table) and the structured candidate profile
(profile_* tables) remain in PostgreSQL.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES_TO_DROP = (
    "resume_project_technologies",
    "resume_projects",
    "resume_certifications",
    "resume_experiences",
    "resume_educations",
    "resume_skills",
    "resume_infos",
)


def upgrade() -> None:
    for table in _TABLES_TO_DROP:
        op.execute(sa.text(f"DROP TABLE IF EXISTS {table} CASCADE"))


def downgrade() -> None:
    op.create_table(
        "resume_infos",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False, unique=True),
        sa.Column("resume_file_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("resumes.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("full_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("email", sa.String(255), nullable=False, server_default=""),
        sa.Column("phone", sa.String(64), nullable=False, server_default=""),
        sa.Column("location", sa.String(255), nullable=False, server_default=""),
        sa.Column("linkedin", sa.String(255), nullable=False, server_default=""),
        sa.Column("github", sa.String(255), nullable=False, server_default=""),
        sa.Column("portfolio", sa.String(255), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("raw_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("parse_status", sa.String(20), nullable=False, server_default="manual"),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column("extracted_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_resume_infos_user_id", "resume_infos", ["user_id"], unique=True)
    op.create_table(
        "resume_skills",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(255), nullable=False),
    )
    op.create_table(
        "resume_educations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("degree", sa.String(255), nullable=False, server_default=""),
        sa.Column("institution", sa.String(255), nullable=False, server_default=""),
        sa.Column("year", sa.String(64), nullable=False, server_default=""),
        sa.Column("grade", sa.String(64), nullable=False, server_default=""),
    )
    op.create_table(
        "resume_experiences",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("role", sa.String(255), nullable=False, server_default=""),
        sa.Column("company", sa.String(255), nullable=False, server_default=""),
        sa.Column("duration", sa.String(64), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "resume_projects",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(255), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "resume_project_technologies",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("project_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("resume_projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(255), nullable=False),
    )
    op.create_table(
        "resume_certifications",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("user_id", sa.Uuid(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("name", sa.String(255), nullable=False, server_default=""),
        sa.Column("issuer", sa.String(255), nullable=False, server_default=""),
        sa.Column("year", sa.String(64), nullable=False, server_default=""),
    )
