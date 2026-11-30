import { AccessNotice } from "@/components/access-notice";
import { AutoRefresh } from "@/components/auto-refresh";
import { CoverageCard, PerformanceCard, TradeList, VerdictCard } from "@/components/paper-cards";
import { Card } from "@/components/ui/card";
import { getPaper } from "@/lib/api";
import { requireAccess } from "@/lib/session";

export const dynamic = "force-dynamic";

export default async function Paper() {
  const access = await requireAccess("portfolio:read");
  if (!access.ok) return <AccessNotice reason={access.reason} />;
  const paper = await getPaper();
  const results = paper?.results;
  return (
    <div className="space-y-6">
      <AutoRefresh seconds={60} />
      <div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Paper trading</h1>
        <p className="mt-1 text-muted">
          <strong className="text-foreground">Paper money only.</strong> Simulated trades on live
          prices: nothing is bought or sold. Not financial advice, and a good result is not
          permission to trade real money.
        </p>
      </div>

      {results?.warning && (
        <div role="note" className="glass rounded-2xl border border-bad/50 bg-bad/10 p-4 text-sm">
          {results.warning}
        </div>
      )}

      {!paper || !results ? (
        <Card>
          <h2 className="font-medium">Paper results unavailable</h2>
          <p className="mt-2 text-sm text-muted">
            The API did not answer. Check the system status page.
          </p>
        </Card>
      ) : !results.test ? (
        <Card>
          <h2 className="font-medium">No paper test yet</h2>
          <p className="mt-2 text-sm text-muted">
            Nothing starts by itself. Read docs/PAPER_TRADING.md, then run this in apps/api:{" "}
            <code className="wrap-anywhere">uv run python -m app.execution start</code>
          </p>
        </Card>
      ) : (
        <>
          {results.test.ended_at && (
            <Card>
              <p className="text-sm">
                This test ended on {results.test.ended_at.slice(0, 10)}: {results.test.end_reason}
              </p>
            </Card>
          )}
          {results.test.settings_differ.length > 0 && (
            <div role="alert" className="glass rounded-2xl border border-bad/50 bg-bad/10 p-4">
              <p className="font-semibold text-bad">No new paper trades are opening.</p>
              <p className="mt-1 wrap-anywhere text-sm">
                These no longer match what the test froze: {results.test.settings_differ.join(", ")}
                . Restore them, or end the test and start a new one.
              </p>
            </div>
          )}
          <VerdictCard results={results} />
          <PerformanceCard results={results} />
          <TradeList title="Open positions" trades={paper.trades.open} />
          <TradeList
            title={
              paper.trades.closed_total > paper.trades.closed.length
                ? `Closed trades (newest ${paper.trades.closed.length} of ${paper.trades.closed_total})`
                : `Closed trades (${paper.trades.closed_total})`
            }
            trades={paper.trades.closed}
          />
          <CoverageCard results={results} />
        </>
      )}
    </div>
  );
}
