"""resume parsing columns on extracted_resumes

Revision ID: 0002
Revises: 0001
Create Date: 2026-01-01

CHANGED: the extracted resume is now produced automatically from the
uploaded PDF — the raw PDF text and the parse outcome are stored next
to the parsed JSON.
"""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("extracted_resumes",
                  sa.Column("raw_text", sa.Text(), nullable=False,
                            server_default=""))
    op.add_column("extracted_resumes",
                  sa.Column("parse_status", sa.String(20), nullable=False,
                            server_default="manual"))
    op.add_column("extracted_resumes",
                  sa.Column("parse_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("extracted_resumes", "parse_error")
    op.drop_column("extracted_resumes", "parse_status")
    op.drop_column("extracted_resumes", "raw_text")
