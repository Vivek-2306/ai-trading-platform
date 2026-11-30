import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import Paper from "@/app/paper/page";
import { getPaper, type PaperResults, type PaperTrades } from "@/lib/api";

vi.mock("@/lib/session", () => import("./session-mock"));
vi.mock("@/lib/api", () => ({ getPaper: vi.fn() }));
vi.mock("@/components/auto-refresh", () => ({ AutoRefresh: () => null }));

const NONE: PaperTrades = { open: [], closed: [], closed_total: 0 };
const empty: PaperResults = {
  test: null,
  status: null,
  warning: null,
  performance: null,
  verdict: null,
  coverage: [],
  not_opened: {},
  gaps_skipped: 0,
  by_series: [],
};
const running: PaperResults = {
  ...empty,
  test: {
    id: 1,
    started_at: "2027-01-01T00:00:00Z",
    ended_at: null,
    end_reason: null,
    capital: "1000",
    settings_differ: [],
  },
  status: "too_early",
  warning: "These rules did NOT pass the one-time locked test.",
  performance: {
    as_of: "2027-01-10T00:00:00Z",
    days: 9,
    closed_trades: 1,
    open_trades: 1,
    metrics: { total_return_pct: -0.42, profit_factor: null, win_rate_pct: 0, warnings: [] },
    benchmark_return_pct: 1.25,
    benchmark_max_drawdown_pct: 3,
    checks: [
      { rule: "At least 30 closed trades and 90 days", passed: false, detail: "1 closed trades" },
      { rule: "Total return above holding the three markets", passed: null, detail: "no price" },
    ],
    prices_as_of: "2027-01-08T00:00:00Z",
    stale_prices: true,
  },
  coverage: [{ timeframe: "1h", expected: 600, on_time: 590, late: 4, missing: 6 }],
  not_opened: { "skipped: max_open_positions": 2 },
};
const trades: PaperTrades = {
  closed_total: 1,
  closed: [
    {
      id: 1,
      symbol: "BTC/USDT",
      timeframe: "1h",
      entry_ts: "2027-01-02T10:11:00Z",
      entry_price: "60000",
      quantity: "0.003",
      stop: "58500",
      target: "63000",
      exit_ts: "2027-01-02T14:00:00Z",
      exit_price: "58470",
      exit_reason: "stop",
      pnl: "-4.2",
      last_price: null,
      last_price_at: null,
    },
  ],
  open: [
    {
      id: 2,
      symbol: "ETH/USDT",
      timeframe: "1d",
      entry_ts: "2027-01-05T00:11:00Z",
      entry_price: "3000",
      quantity: "0.06",
      stop: "2850",
      target: "3300",
      exit_ts: null,
      exit_price: null,
      exit_reason: null,
      pnl: "1.5",
      last_price: "3030",
      last_price_at: "2027-01-08T00:00:00Z",
    },
  ],
};

afterEach(cleanup);

async function show(value: Awaited<ReturnType<typeof getPaper>>) {
  vi.mocked(getPaper).mockResolvedValue(value);
  render(await Paper());
}

describe("paper trading page", () => {
  it("always says it is paper money", async () => {
    await show(null);

    expect(screen.getByText("Paper money only.")).toBeDefined();
    expect(screen.getByText("Paper results unavailable")).toBeDefined();
  });

  it("explains that no test starts by itself", async () => {
    await show({ results: empty, trades: NONE });

    expect(screen.getByText("No paper test yet")).toBeDefined();
    expect(screen.getByText("uv run python -m app.execution start")).toBeDefined();
  });

  it("shows progress as not a verdict, with the warning, trades and downtime", async () => {
    await show({ results: running, trades });

    expect(screen.getByText("Too early to say")).toBeDefined();
    expect(screen.getByText(/This is not a verdict/)).toBeDefined();
    expect(screen.getByRole("note").textContent).toContain("did NOT pass");
    expect(screen.getByText("Not met")).toBeDefined();
    expect(screen.getByText("Unknown")).toBeDefined();
    expect(screen.getByText(/Stop-loss: sold 58,470/)).toBeDefined();
    expect(screen.getByText(/Open\. Stop 2,850.*the price on 2027-01-08/)).toBeDefined();
    expect(screen.getByText("Results as of 2027-01-10 00:00 UTC")).toBeDefined();
    expect(screen.getByRole("alert").textContent).toContain("Prices are stale");
    expect(screen.getByText("Closed trades (1)")).toBeDefined();
    expect(screen.getByText(/590 of 600 on time, 4 late, 6/)).toBeDefined();
    expect(screen.getByText("BUY not opened (skipped: max open positions): 2")).toBeDefined();
  });

  it("shows the stored verdict and warns when settings no longer match", async () => {
    const judged: PaperResults = {
      ...running,
      status: "fail",
      test: running.test && { ...running.test, settings_differ: ["capital"] },
      verdict: {
        status: "fail",
        decided_as_of: "2027-04-01T00:00:00Z",
        checks: [{ rule: "Total return above 0 after costs", passed: false, detail: "-2.00%" }],
      },
    };

    await show({ results: judged, trades: NONE });

    expect(screen.getByText("Failed the paper test")).toBeDefined();
    expect(screen.getByText(/Decided as of 2027-04-01 00:00 UTC/)).toBeDefined();
    const alerts = screen.getAllByRole("alert").map((alert) => alert.textContent);
    expect(alerts).toHaveLength(2); // changed settings, and the stale prices
    expect(alerts[0]).toContain("capital");
  });
});
