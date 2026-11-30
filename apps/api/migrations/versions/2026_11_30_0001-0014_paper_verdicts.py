"""The one verdict of a paper test (append-only).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "paper_verdicts",
        sa.Column("test_id", sa.BigInteger(), nullable=False),
        sa.Column("decided_as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pass', 'fail')", name="ck_paper_verdicts_status_known"),
        sa.ForeignKeyConstraint(
            ["test_id"],
            ["paper_tests.id"],
            name="fk_paper_verdicts_test_id_paper_tests",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("test_id", name="pk_paper_verdicts"),
    )
    op.execute(
        "CREATE TRIGGER paper_verdicts_append_only BEFORE UPDATE OR DELETE ON paper_verdicts "
        "FOR EACH ROW EXECUTE FUNCTION forbid_audit_changes()"
    )
    op.execute(
        "CREATE TRIGGER paper_verdicts_no_truncate BEFORE TRUNCATE ON paper_verdicts "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_changes()"
    )


def downgrade() -> None:
    kept = op.get_bind().execute(sa.text("SELECT count(*) FROM paper_verdicts")).scalar()
    if kept:
        raise RuntimeError(f"refusing to drop paper_verdicts: it holds {kept} verdict(s).")
    op.drop_table("paper_verdicts")
