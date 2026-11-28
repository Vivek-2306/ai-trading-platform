"""news scores

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_scores",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("news_id", sa.BigInteger(), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("sentiment", sa.Numeric(4, 3), nullable=True),
        sa.Column("relevance", sa.Numeric(4, 3), nullable=True),
        sa.Column(
            "assets", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
        sa.Column("scored_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('ok', 'rejected')", name="ck_news_scores_status_known"),
        sa.CheckConstraint(
            "status <> 'ok' OR (sentiment IS NOT NULL AND relevance IS NOT NULL)",
            name="ck_news_scores_ok_has_values",
        ),
        sa.CheckConstraint("sentiment BETWEEN -1 AND 1", name="ck_news_scores_sentiment_in_range"),
        sa.CheckConstraint("relevance BETWEEN 0 AND 1", name="ck_news_scores_relevance_in_range"),
        sa.ForeignKeyConstraint(
            ["news_id"],
            ["news_items.id"],
            name="fk_news_scores_news_id_news_items",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_news_scores"),
        sa.UniqueConstraint("news_id", "prompt_version", name="uq_news_scores_news_id"),
    )
    op.create_index("ix_news_scores_scored_at", "news_scores", ["scored_at"])


def downgrade() -> None:
    op.drop_table("news_scores")
