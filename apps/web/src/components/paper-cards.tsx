import { Card } from "@/components/ui/card";
import type { PaperCheck, PaperResults, PaperTrade } from "@/lib/api";
import { day, money, num, pct } from "@/lib/format";
import { cn } from "@/lib/utils";

const HEADLINES: Record<string, string> = {
  too_early: "Too early to say",
  waiting_for_data: "Minimums met: the verdict is waiting for data to settle",
  pass: "Passed the paper test",
  fail: "Failed the paper test",
  not_judged: "Not judged: the test ended too soon",
};

const MARKS = {
  met: { text: "Met", className: "text-good" },
  unmet: { text: "Not met", className: "text-bad" },
  unknown: { text: "Unknown", className: "text-muted" },
};

const mark = (passed: boolean | null) =>
  passed === null ? MARKS.unknown : passed ? MARKS.met : MARKS.unmet;

const REASONS: Record<string, string> = {
  stop: "Stop-loss",
  target: "Target",
  signal: "SELL signal",
};

const tone = (value: string | number | null | undefined) =>
  value === null || value === undefined ? "" : Number(value) >= 0 ? "text-good" : "text-bad";

const time = (iso: string) => `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC`;

function Stat({ label, value, className }: { label: string; value: string; className?: string }) {
  return (
    <div>
      <dt className="text-xs text-muted">{label}</dt>
      <dd className={cn("text-base font-semibold tabular-nums", className)}>{value}</dd>
    </div>
  );
}

/** The stored verdict if there is one; otherwise where the rules stand, clearly not a verdict. */
export function VerdictCard({ results }: { results: PaperResults }) {
  const verdict = results.verdict;
  const checks: PaperCheck[] = verdict?.checks ?? results.performance?.checks ?? [];
  return (
    <Card>
      <h2 className="text-lg font-semibold">{HEADLINES[results.status ?? ""] ?? "Unknown"}</h2>
      <p className="mt-1 text-sm text-muted">
        {verdict
          ? `Decided as of ${time(verdict.decided_as_of)} from the rules fixed in advance. It does not change.`
          : "Where the rules fixed in advance stand today. This is not a verdict."}
      </p>
      <ul className="mt-3 divide-y divide-foreground/10">
        {checks.map((check) => (
          <li key={check.rule} className="flex items-start justify-between gap-3 py-2">
            <div className="min-w-0">
              <p className="text-sm">{check.rule}</p>
              <p className="text-xs text-muted">{check.detail}</p>
            </div>
            <span className={cn("shrink-0 text-sm font-medium", mark(check.passed).className)}>
              {mark(check.passed).text}
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function PerformanceCard({ results }: { results: PaperResults }) {
  const now = results.performance;
  if (!now) return null;
  const m = now.metrics;
  return (
    <Card>
      <h2 className="font-medium">Results as of {time(now.as_of)}</h2>
      <p className="text-sm text-muted">
        Since {day(results.test?.started_at ?? now.as_of)}, starting with{" "}
        {money(results.test?.capital)} USDT of paper money.
      </p>
      <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat
          label="Return"
          value={pct(m.total_return_pct, 2)}
          className={tone(m.total_return_pct)}
        />
        <Stat label="Holding the markets" value={pct(now.benchmark_return_pct, 2)} />
        <Stat label="Worst fall" value={pct(m.max_drawdown_pct, 2)} />
        <Stat label="Profit factor" value={num(m.profit_factor)} />
        <Stat label="Closed trades" value={String(now.closed_trades)} />
        <Stat label="Open" value={String(now.open_trades)} />
        <Stat label="Win rate" value={pct(m.win_rate_pct, 0)} />
        <Stat label="Fees (closed)" value={money(m.fees_paid)} />
      </dl>
      {now.stale_prices && (
        <p role="alert" className="mt-2 text-sm text-bad">
          Prices are stale
          {now.prices_as_of ? `: the oldest is from ${time(now.prices_as_of)}.` : "."} Check that
          the services are running.
        </p>
      )}
      {(m.warnings ?? []).map((warning) => (
        <p key={warning} role="note" className="mt-2 text-sm text-bad">
          {warning}
        </p>
      ))}
    </Card>
  );
}

export function TradeList({ title, trades }: { title: string; trades: PaperTrade[] }) {
  return (
    <Card>
      <h2 className="font-medium">{title}</h2>
      {trades.length === 0 ? (
        <p className="mt-2 text-sm text-muted">None.</p>
      ) : (
        <ul className="mt-2 divide-y divide-foreground/10">
          {trades.map((trade) => (
            <li key={trade.id} className="py-3">
              <div className="flex items-baseline justify-between gap-3">
                <p className="font-medium">
                  {trade.symbol} <span className="text-sm text-muted">{trade.timeframe}</span>
                </p>
                <p className={cn("font-semibold tabular-nums", tone(trade.pnl))}>
                  {money(trade.pnl)} USDT
                </p>
              </div>
              <p className="mt-1 wrap-anywhere text-sm text-muted">
                Bought {money(trade.entry_price)} on {time(trade.entry_ts)}.{" "}
                {trade.exit_ts
                  ? `${REASONS[trade.exit_reason ?? ""] ?? trade.exit_reason}: sold ${money(trade.exit_price)} on ${time(trade.exit_ts)}.`
                  : `Open. Stop ${money(trade.stop)}, target ${money(trade.target)}. The result is as if sold at ${money(trade.last_price)}${trade.last_price_at ? `, the price on ${time(trade.last_price_at)}` : ""}.`}
              </p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

/** Time the services were off shows up as missing or late signals. */
export function CoverageCard({ results }: { results: PaperResults }) {
  const notOpened = Object.entries(results.not_opened);
  return (
    <Card>
      <h2 className="font-medium">Downtime and missed trades</h2>
      <ul className="mt-2 space-y-1 text-sm">
        {results.coverage.map((c) => (
          <li key={c.timeframe}>
            {c.timeframe} signals: {c.on_time} of {c.expected} on time, {c.late} late, {c.missing}{" "}
            missing
          </li>
        ))}
        {notOpened.map(([reason, count]) => (
          <li key={reason} className="wrap-anywhere">
            BUY not opened ({reason.replaceAll("_", " ")}): {count}
          </li>
        ))}
        {results.gaps_skipped > 0 && (
          <li>Missing price candles skipped while closing trades: {results.gaps_skipped}</li>
        )}
      </ul>
    </Card>
  );
}
