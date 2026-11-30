"""Paper trading account: tests, orders and fills (append-only).

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30

The triggers guard against mistakes; like the other audit tables, they are not a security
boundary against the table's owner.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

MONEY = sa.Numeric(38, 18)


def _json(name: str, *, default: str | None = None) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), server_default=default, nullable=False
    )


def _time(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _ref(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=f"fk_{table}_{column}_{target}", ondelete="RESTRICT"
    )


def upgrade() -> None:
    op.create_table(
        "paper_tests",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        _time("started_at"),
        sa.Column("capital", MONEY, nullable=False),
        _json("limits"),
        sa.Column("fee_pct", sa.Numeric(8, 4), nullable=False),
        sa.Column("slippage_bps", sa.Numeric(8, 4), nullable=False),
        sa.Column("rule_version", sa.String(length=32), nullable=False),
        sa.Column("strategy_fingerprint", sa.String(length=16), nullable=False),
        sa.Column("engine_fingerprint", sa.String(length=16), nullable=False),
        _time("ended_at", nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("capital > 0", name="ck_paper_tests_capital_positive"),
        sa.CheckConstraint(
            "(ended_at IS NULL) = (end_reason IS NULL)", name="ck_paper_tests_end_is_complete"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_paper_tests"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_paper_tests_one_active ON paper_tests ((true)) "
        "WHERE ended_at IS NULL"
    )
    op.create_table(
        "paper_orders",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("test_id", sa.BigInteger(), nullable=False),
        sa.Column("signal_id", sa.BigInteger(), nullable=False),
        sa.Column("instrument_id", sa.Integer(), nullable=False),
        sa.Column("timeframe", sa.String(length=4), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("reason", sa.String(length=32), server_default="", nullable=False),
        _time("created_at"),
        sa.CheckConstraint(
            "status IN ('accepted', 'missed', 'skipped')", name="ck_paper_orders_status_known"
        ),
        _ref("paper_orders", "test_id", "paper_tests"),
        _ref("paper_orders", "signal_id", "signals"),
        _ref("paper_orders", "instrument_id", "instruments"),
        sa.PrimaryKeyConstraint("id", name="pk_paper_orders"),
        sa.UniqueConstraint("signal_id", name="uq_paper_orders_signal_id"),
    )
    op.create_index("ix_paper_orders_test_id", "paper_orders", ["test_id"])
    op.create_table(
        "paper_fills",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("order_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        _time("ts"),
        sa.Column("price", MONEY, nullable=True),
        sa.Column("quantity", MONEY, nullable=True),
        sa.Column("fee", MONEY, nullable=True),
        sa.Column("stop", MONEY, nullable=True),
        sa.Column("target", MONEY, nullable=True),
        sa.Column("pnl", MONEY, nullable=True),
        sa.Column("reason", sa.String(length=32), server_default="", nullable=False),
        _json("details", default="{}"),
        _time("created_at"),
        sa.CheckConstraint("kind IN ('entry', 'exit', 'cancel')", name="ck_paper_fills_kind_known"),
        # COALESCE: a NULL must fail the check, not slip through it.
        sa.CheckConstraint(
            "kind = 'cancel' OR COALESCE(price > 0 AND quantity > 0 AND fee >= 0, false)",
            name="ck_paper_fills_fill_has_values",
        ),
        sa.CheckConstraint(
            "kind <> 'entry' OR COALESCE(stop < price AND target > price, false)",
            name="ck_paper_fills_entry_has_plan",
        ),
        sa.CheckConstraint("kind <> 'exit' OR pnl IS NOT NULL", name="ck_paper_fills_exit_has_pnl"),
        _ref("paper_fills", "order_id", "paper_orders"),
        sa.PrimaryKeyConstraint("id", name="pk_paper_fills"),
        sa.UniqueConstraint("order_id", "kind", name="uq_paper_fills_order_id"),
    )
    op.create_index("ix_paper_fills_order_id", "paper_fills", ["order_id"])
    op.execute(
        "CREATE UNIQUE INDEX uq_paper_fills_opening ON paper_fills (order_id) "
        "WHERE kind IN ('entry', 'cancel')"
    )

    # A test may only be ended, once. Nothing else about it can change.
    op.execute(
        """
        CREATE FUNCTION paper_test_guard() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND OLD.ended_at IS NULL AND NEW.ended_at IS NOT NULL
               AND (to_jsonb(NEW) - 'ended_at' - 'end_reason')
                 = (to_jsonb(OLD) - 'ended_at' - 'end_reason') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'paper tests are append-only: only ending one is allowed'
                USING ERRCODE = 'integrity_constraint_violation';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER paper_tests_guard BEFORE UPDATE OR DELETE ON paper_tests "
        "FOR EACH ROW EXECUTE FUNCTION paper_test_guard()"
    )
    # An accepted order needs a BUY signal that went through the risk engine, whatever code
    # inserts it, and it must be about the same instrument and timeframe.
    op.execute(
        """
        CREATE FUNCTION paper_order_guard() RETURNS trigger AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM signals s
                WHERE s.id = NEW.signal_id
                  AND s.instrument_id = NEW.instrument_id AND s.timeframe = NEW.timeframe
                  AND (NEW.status <> 'accepted' OR (
                       s.action = 'BUY' AND COALESCE(s.risk ->> 'assessed' = 'true', false)))
            ) THEN
                RAISE EXCEPTION 'a paper order needs its own risk-approved BUY signal'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER paper_orders_needs_buy BEFORE INSERT ON paper_orders "
        "FOR EACH ROW EXECUTE FUNCTION paper_order_guard()"
    )
    # Fills only for accepted orders; an exit only after an entry.
    op.execute(
        """
        CREATE FUNCTION paper_fill_guard() RETURNS trigger AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM paper_orders o WHERE o.id = NEW.order_id AND o.status = 'accepted'
            ) OR (NEW.kind = 'exit' AND NOT EXISTS (
                SELECT 1 FROM paper_fills f WHERE f.order_id = NEW.order_id AND f.kind = 'entry'
            )) THEN
                RAISE EXCEPTION 'a paper fill needs an accepted order, and an exit needs an entry'
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER paper_fills_needs_order BEFORE INSERT ON paper_fills "
        "FOR EACH ROW EXECUTE FUNCTION paper_fill_guard()"
    )
    for table in ("paper_orders", "paper_fills"):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_audit_changes()"
        )
    for table in ("paper_tests", "paper_orders", "paper_fills"):
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_audit_changes()"
        )


def downgrade() -> None:
    # The paper record is the evidence of a forward test: never drop it silently.
    tests = op.get_bind().execute(sa.text("SELECT count(*) FROM paper_tests")).scalar()
    if tests:
        raise RuntimeError(f"refusing to drop the paper account: it holds {tests} test(s).")
    op.drop_table("paper_fills")
    op.drop_table("paper_orders")
    op.drop_table("paper_tests")
    for function in ("paper_fill_guard", "paper_order_guard", "paper_test_guard"):
        op.execute(f"DROP FUNCTION IF EXISTS {function}()")
