"""news embeddings

Revision ID: 0011
Revises: 0010
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # No vector index: a few hundred articles a day are quick to compare exactly.
    op.create_table(
        "news_embeddings",
        sa.Column("news_id", sa.BigInteger(), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("embedding", Vector(1024), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["news_id"],
            ["news_items.id"],
            name="fk_news_embeddings_news_id_news_items",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("news_id", "model", name="pk_news_embeddings"),
    )


def downgrade() -> None:
    op.drop_table("news_embeddings")
