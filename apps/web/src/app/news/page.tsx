import Link from "next/link";
import { AccessNotice } from "@/components/access-notice";
import { NewsFeed } from "@/components/news-feed";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, SelectField } from "@/components/ui/field";
import { getNews, getNewsSources } from "@/lib/api";
import { cleanFilters, NEWS_ASSETS, sourceName } from "@/lib/news";
import { requireAccess } from "@/lib/session";

export const dynamic = "force-dynamic";

export default async function News({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const access = await requireAccess("market:read");
  if (!access.ok) return <AccessNotice reason={access.reason} />;
  const filters = cleanFilters(await searchParams);
  const [page, sources] = await Promise.all([getNews(filters), getNewsSources()]);
  // A filter taken from the address stays selectable even if no such news is stored.
  const choices = [...new Set([...(sources ?? []), ...(filters.source ? [filters.source] : [])])];
  const filtered = Object.keys(filters).length > 0;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">News</h1>
        <p className="mt-1 text-muted">
          Saved crypto and gold headlines, newest first. AI summaries and ratings can be wrong, so
          open the article before relying on one. They are not advice and never place a trade.
        </p>
      </div>

      <Card>
        {/* A plain form: filtering works before any script has loaded. The key resets the
            fields when the address changes. */}
        <search>
          <form
            key={JSON.stringify(filters)}
            action="/news"
            method="get"
            className="grid gap-3 sm:grid-cols-[9rem_12rem_1fr_auto] sm:items-end"
          >
            <SelectField label="Asset" name="asset" defaultValue={filters.asset ?? ""}>
              <option value="">All</option>
              {NEWS_ASSETS.map((asset) => (
                <option key={asset} value={asset}>
                  {asset}
                </option>
              ))}
            </SelectField>
            <SelectField label="Source" name="source" defaultValue={filters.source ?? ""}>
              <option value="">All</option>
              {choices.map((source) => (
                <option key={source} value={source}>
                  {sourceName(source)}
                </option>
              ))}
            </SelectField>
            <Field
              label="Search words"
              name="q"
              type="search"
              maxLength={200}
              defaultValue={filters.q ?? ""}
            />
            <Button type="submit" variant="solid">
              Search
            </Button>
          </form>
        </search>
        {filtered && (
          <p className="mt-3 text-sm">
            <Link href="/news" className="text-accent underline">
              Clear filters
            </Link>
          </p>
        )}
        {filters.asset && (
          <p className="mt-2 text-sm text-muted">
            Only articles the AI has rated can be filtered by asset. Without an AI key, nothing is
            rated.
          </p>
        )}
      </Card>

      {page === null ? (
        <Card>
          <h2 className="font-medium">News unavailable</h2>
          <p className="mt-2 text-sm text-muted">
            The API did not answer. Check the system status page.
          </p>
        </Card>
      ) : (
        <NewsFeed key={JSON.stringify(filters)} initial={page} filters={filters} />
      )}
    </div>
  );
}
