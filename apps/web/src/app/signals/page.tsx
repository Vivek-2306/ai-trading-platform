import { AccessNotice } from "@/components/access-notice";
import { AutoRefresh } from "@/components/auto-refresh";
import { ActionBadge, formatCandleTime, SignalCard } from "@/components/signal-card";
import { Card } from "@/components/ui/card";
import { can } from "@/lib/access";
import { getKillSwitchActive, getLatestSignals, getRecentSignals, getRiskStatus } from "@/lib/api";
import { requireAccess } from "@/lib/session";

export const dynamic = "force-dynamic";

export default async function Signals() {
  const access = await requireAccess("market:read");
  if (!access.ok) return <AccessNotice reason={access.reason} />;
  // The limits include capital: only roles that may see the portfolio ask for them.
  const portfolio = can(access.user, "portfolio:read");
  const [latest, recent, risk, flag] = await Promise.all([
    getLatestSignals(),
    getRecentSignals(20),
    portfolio ? getRiskStatus() : null,
    portfolio ? null : getKillSwitchActive(),
  ]);

  return (
    <div className="space-y-6">
      <AutoRefresh seconds={60} />
      <div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Signals</h1>
        <p className="mt-1 text-muted">
          Research output from plain, tested rules. Not financial advice. NO TRADE is a valid
          answer, and agreement is a score of how much the rules agree, not a chance of winning.
        </p>
      </div>

      {flag && (
        <div role="alert" className="glass rounded-2xl border border-bad/50 bg-bad/10 p-4">
          <p className="font-semibold text-bad">Kill switch is ON: no signal is actionable.</p>
        </div>
      )}

      {risk?.kill_switch.active && (
        <div role="alert" className="glass rounded-2xl border border-bad/50 bg-bad/10 p-4">
          <p className="font-semibold text-bad">Kill switch is ON: no signal is actionable.</p>
          <p className="mt-1 text-sm">
            {risk.kill_switch.reason}
            {risk.kill_switch.actor ? ` (by ${risk.kill_switch.actor})` : ""}
          </p>
        </div>
      )}

      {latest === null ? (
        <Card>
          <h2 className="font-medium">Signals unavailable</h2>
          <p className="mt-2 text-sm text-muted">
            The API did not answer. Check the system status page.
          </p>
        </Card>
      ) : latest.length === 0 ? (
        <Card>
          <h2 className="font-medium">No signals yet</h2>
          <p className="mt-2 text-sm text-muted">
            The signal job runs ten minutes past every hour, once candles are loaded.
          </p>
        </Card>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2">
          {latest.map((signal) => (
            <SignalCard key={signal.id} signal={signal} />
          ))}
        </div>
      )}

      {risk && (
        <Card>
          <h2 className="font-medium">Risk limits</h2>
          <p className="mt-2 text-sm text-muted">
            Every BUY is checked against these before it can be actionable. Risk per trade{" "}
            {risk.limits.risk_per_trade_pct}% of capital (
            {Number(risk.limits.capital).toLocaleString("en-US")} USDT), at most{" "}
            {risk.limits.max_capital_share_pct}% of capital in one position, and at least{" "}
            {risk.limits.min_risk_reward} of reward per 1 of risk.{" "}
            {risk.portfolio_tracked
              ? `A paper test is running, so the open-position limit (${risk.limits.max_open_positions}), the daily-loss limit (${risk.limits.max_daily_loss_pct}% of capital), the daily trade cap and the pause after losses are checked against its simulated trades.`
              : `The open-position limit (${risk.limits.max_open_positions}), the daily-loss limit (${risk.limits.max_daily_loss_pct}% of capital), the daily trade cap and the pause after losses are not in force: no paper test is running, so there are no positions to check them against.`}
          </p>
        </Card>
      )}

      {recent && recent.length > 0 && (
        <section aria-labelledby="history">
          <h2 id="history" className="mb-3 text-lg font-semibold">
            Recent history
          </h2>
          <Card className="p-2 sm:p-4">
            <ul className="divide-y divide-foreground/10">
              {recent.map((signal) => (
                <li
                  key={signal.id}
                  className="flex flex-wrap items-center justify-between gap-2 px-2 py-3"
                >
                  <div>
                    <span className="font-medium">{signal.symbol}</span>{" "}
                    <span className="text-sm text-muted">
                      {signal.timeframe} · {formatCandleTime(signal.candle_ts)}
                    </span>
                  </div>
                  <ActionBadge action={signal.action} />
                </li>
              ))}
            </ul>
          </Card>
        </section>
      )}
    </div>
  );
}
