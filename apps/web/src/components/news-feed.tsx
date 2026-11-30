"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { loadNews } from "@/app/news/actions";
import { formatCandleTime } from "@/components/signal-card";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  type NewsFilters,
  type NewsItem,
  type NewsPage,
  type Shown,
  sourceName,
  webLink,
  withFirstPage,
} from "@/lib/news";

export const POLL_MS = 3000;
/** About half a minute: a fetch of every source normally takes a few seconds. */
export const MAX_POLLS = 10;

type Refresh = "idle" | "checking" | "failed" | "late";

function Article({ item }: { item: NewsItem }) {
  const link = webLink(item.url);
  return (
    <Card>
      <h2 className="font-medium wrap-anywhere">
        {link ? (
          <a href={link} target="_blank" rel="noopener noreferrer" className="hover:underline">
            {item.title}
          </a>
        ) : (
          item.title
        )}
      </h2>
      <p className="mt-1 text-sm text-muted wrap-anywhere">
        {sourceName(item.source)} · {formatCandleTime(item.published_at)}
      </p>
      {item.text && (
        <div className="mt-2">
          <span className="rounded-full bg-foreground/10 px-2 py-0.5 text-xs font-semibold text-muted">
            {item.text_by === "ai" ? "AI summary" : "From the publisher"}
          </span>
          {/* Text from outside or from the AI: React shows it as plain text. */}
          <p className="mt-2 text-sm wrap-anywhere">{item.text}</p>
        </div>
      )}
      {item.rating && (
        <p className="mt-2 text-xs text-muted">
          AI rating: sentiment {item.rating.sentiment > 0 ? "+" : ""}
          {item.rating.sentiment.toFixed(2)} (from -1 to +1), relevance{" "}
          {item.rating.relevance.toFixed(2)} (0 to 1)
          {item.rating.assets.length ? ` · ${item.rating.assets.join(", ")}` : ""}
        </p>
      )}
    </Card>
  );
}

export function NewsFeed({ initial, filters }: { initial: NewsPage; filters: NewsFilters }) {
  const [shown, setShown] = useState<Shown>({
    items: initial.items,
    nextCursor: initial.next_cursor,
  });
  const [updatedAt, setUpdatedAt] = useState(initial.updated_at);
  const [refresh, setRefresh] = useState<Refresh>(initial.refreshing ? "checking" : "idle");
  const [loading, setLoading] = useState(false);
  const [moreFailed, setMoreFailed] = useState(false);
  // What the saved news said when this page opened, to tell a finished fetch from a failed one.
  const openedWith = useRef(initial.updated_at);

  /** Read the newest saved news again. True when there is nothing more to wait for. */
  const check = useCallback(async (): Promise<boolean> => {
    const page = await loadNews(filters, null).catch(() => null);
    if (!page || page.refreshing) return false;
    setShown((current) => withFirstPage(current, page));
    setUpdatedAt(page.updated_at);
    setRefresh(page.updated_at === openedWith.current ? "failed" : "idle");
    return true;
  }, [filters]);

  useEffect(() => {
    if (!initial.refreshing) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let polls = 0;
    const next = () => {
      timer = setTimeout(async () => {
        polls += 1;
        const done = await check();
        if (stopped || done) return;
        if (polls >= MAX_POLLS) setRefresh("late");
        else next();
      }, POLL_MS);
    };
    next();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [initial.refreshing, check]);

  async function loadMore() {
    if (!shown.nextCursor) return;
    setLoading(true);
    setMoreFailed(false);
    const page = await loadNews(filters, shown.nextCursor).catch(() => null);
    setLoading(false);
    if (!page) {
      setMoreFailed(true);
      return;
    }
    setShown((current) => {
      const have = new Set(current.items.map((item) => item.id));
      return {
        items: [...current.items, ...page.items.filter((item) => !have.has(item.id))],
        nextCursor: page.next_cursor,
      };
    });
  }

  const when = updatedAt ? formatCandleTime(updatedAt) : "not yet";
  return (
    <div className="space-y-4">
      <p role="status" className="text-sm text-muted">
        Last fetched from a news source: {when}.
        {refresh === "checking" && " Checking for newer news…"}
        {refresh === "failed" && " The latest fetch did not work. Showing saved news."}
        {refresh === "late" &&
          " Newer news has not arrived yet. Showing saved news. Is the worker running?"}
      </p>
      {shown.items.length === 0 ? (
        <Card>
          <h2 className="font-medium">
            {Object.keys(filters).length ? "No news matches these filters" : "No news yet"}
          </h2>
          <p className="mt-2 text-sm text-muted">
            {Object.keys(filters).length
              ? "Try fewer filters or other words."
              : "The worker fetches news on a schedule. Check that it is running."}
          </p>
        </Card>
      ) : (
        <ul className="space-y-3">
          {shown.items.map((item) => (
            <li key={item.id}>
              <Article item={item} />
            </li>
          ))}
        </ul>
      )}
      {moreFailed && (
        <p role="alert" className="text-sm text-bad">
          Could not load more. Try again.
        </p>
      )}
      {shown.nextCursor && (
        <div className="flex justify-center">
          <Button type="button" onClick={loadMore} disabled={loading}>
            {loading ? "Loading…" : "Load more"}
          </Button>
        </div>
      )}
    </div>
  );
}
