"""signal explanations

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def _list(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "signal_explanations",
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        _list("case_for"),
        _list("risks"),
        _list("news"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('ok', 'rejected')", name="ck_signal_explanations_status_known"
        ),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name="fk_signal_explanations_signal_id_signals",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("signal_id", name="pk_signal_explanations"),
    )


def downgrade() -> None:
    op.drop_table("signal_explanations")
