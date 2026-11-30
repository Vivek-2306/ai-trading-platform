"""Old news text is removed: mark removed articles, and keep room for the AI summary.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("news_items", sa.Column("text_removed_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_news_items_removed_has_no_text",
        "news_items",
        "text_removed_at IS NULL OR (title = '' AND summary = '' AND url = '')",
    )
    op.create_index(
        "ix_news_items_text_kept",
        "news_items",
        ["first_seen_at"],
        postgresql_where=sa.text("text_removed_at IS NULL"),
    )
    op.add_column("news_scores", sa.Column("summary", sa.Text(), server_default="", nullable=False))


def downgrade() -> None:
    # The removed text cannot come back: those rows stay empty.
    op.drop_column("news_scores", "summary")
    op.drop_index("ix_news_items_text_kept", table_name="news_items")
    op.drop_constraint("ck_news_items_removed_has_no_text", "news_items", type_="check")
    op.drop_column("news_items", "text_removed_at")
