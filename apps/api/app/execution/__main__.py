"""Command line for the paper account. Simulated money only.

cd apps/api
uv run python -m app.execution status
uv run python -m app.execution start --yes
uv run python -m app.execution end --reason "changed my risk limits"
uv run python -m app.execution report            # shows amounts: do not commit it
"""

import argparse
import asyncio
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.execution.account import PaperError, active_test, differences, end_test, start_test
from app.execution.report import latest_test, render, results
from app.risk.limits import get_risk_limits


async def _main(args: argparse.Namespace) -> int:
    limits = get_risk_limits()
    if args.command == "start" and not args.yes:
        print(  # noqa: T201
            "This starts a paper test (simulated money) and freezes these settings:\n"
            f"  capital {limits.capital}  risk per trade {limits.risk_per_trade_pct}%  "
            f"daily loss limit {limits.max_daily_loss_pct}%  "
            f"open positions {limits.max_open_positions}\n"
            "Read docs/PAPER_TRADING.md, then run again with --yes."
        )
        return 3
    engine = create_async_engine(get_settings().database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            if args.command == "report":
                wanted = await latest_test(session, args.test_id)
                if wanted is None:
                    print("there is no such paper test (none has been started?)")  # noqa: T201
                    return 2
                print(render(await results(session, wanted, datetime.now(UTC))))  # noqa: T201
                return 0
            if args.command == "start":
                test = await start_test(session, limits)
                print(f"paper test {test.id} started")  # noqa: T201
            elif args.command == "end":
                test = await end_test(session, args.reason)
                print(f"paper test {test.id} ended")  # noqa: T201
            else:
                running = await active_test(session)
                if running is None:
                    print("no paper test is running")  # noqa: T201
                    return 0
                print(  # noqa: T201
                    f"paper test {running.id} running since {running.started_at.isoformat()}, "
                    f"capital {running.capital:f}"
                )
                changed = differences(running, limits)
                if changed:
                    print(f"NO NEW TRADES: settings differ ({', '.join(changed)})")  # noqa: T201
            return 0
    except PaperError as error:
        print(f"REFUSED: {error}")  # noqa: T201
        return 2
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage the paper (simulated) account.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status")
    sub.add_parser("report").add_argument("--test-id", type=int)
    sub.add_parser("start").add_argument("--yes", action="store_true", help="confirm")
    sub.add_parser("end").add_argument("--reason", required=True)
    raise SystemExit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()
