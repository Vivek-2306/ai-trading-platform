/** News types and rules shared by the server and the browser. No server-only imports here. */

export const NEWS_ASSETS = ["BTC", "ETH", "GOLD"] as const;

export type NewsItem = {
  id: number;
  source: string;
  title: string;
  url: string;
  /** The short text under the title; `text_by` says who wrote it. Plain text only. */
  text: string;
  text_by: "ai" | "publisher" | "none" | string;
  published_at: string;
  first_seen_at: string;
  rating: { sentiment: number; relevance: number; assets: string[] } | null;
};

export type NewsPage = {
  items: NewsItem[];
  next_cursor: string | null;
  updated_at: string | null;
  /** A background fetch is on the way: reading again shortly may show more. */
  refreshing: boolean;
};

export type NewsFilters = { asset?: (typeof NEWS_ASSETS)[number]; source?: string; q?: string };

/** Only filters the API accepts, from a web address or a server action's input. */
export function cleanFilters(raw: unknown): NewsFilters {
  const value = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>;
  const text = (name: string, max: number): string | undefined => {
    const found = value[name];
    if (typeof found !== "string") return undefined;
    const trimmed = found.replaceAll("\u0000", "").trim().slice(0, max);
    return trimmed || undefined;
  };
  const asset = NEWS_ASSETS.find((a) => a === value.asset);
  const source = text("source", 64);
  const q = text("q", 200);
  return { ...(asset && { asset }), ...(source && { source }), ...(q && { q }) };
}

export const sourceName = (source: string): string =>
  source === "finnhub" ? "Finnhub" : source.replace(/^rss:/, "");

/** The link, only if it is an ordinary web address: it comes from an outside feed. */
export function webLink(url: string): string | null {
  return /^https?:\/\//i.test(url) ? url : null;
}

const newestFirst = (a: NewsItem, b: NewsItem): number =>
  Date.parse(b.published_at) - Date.parse(a.published_at) || b.id - a.id;

export type Shown = { items: NewsItem[]; nextCursor: string | null };

/** Fold a freshly read first page into what is on screen, keeping older pages already
 * loaded. If the two share no article, more arrived than one page holds: keeping the old
 * ones would leave a hidden hole, so only the new page is shown. */
export function withFirstPage(shown: Shown, page: NewsPage): Shown {
  const fresh = new Set(page.items.map((item) => item.id));
  const overlaps = shown.items.some((item) => fresh.has(item.id));
  if (!overlaps && page.next_cursor !== null) {
    return { items: page.items, nextCursor: page.next_cursor };
  }
  const older = shown.items.filter((item) => !fresh.has(item.id));
  return {
    items: [...page.items, ...older].sort(newestFirst),
    nextCursor: shown.items.length ? shown.nextCursor : page.next_cursor,
  };
}
