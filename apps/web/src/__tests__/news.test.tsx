import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { loadNews } from "@/app/news/actions";
import News from "@/app/news/page";
import { MAX_POLLS, NewsFeed, POLL_MS } from "@/components/news-feed";
import { getNews, getNewsSources } from "@/lib/api";
import { cleanFilters, type NewsItem, type NewsPage, webLink, withFirstPage } from "@/lib/news";
import { requireAccess } from "@/lib/session";
import { VIEWER } from "./session-mock";

vi.mock("@/lib/api", () => ({ getNews: vi.fn(), getNewsSources: vi.fn() }));
vi.mock("@/lib/session", () => ({ requireAccess: vi.fn() }));

const article = (id: number, over: Partial<NewsItem> = {}): NewsItem => ({
  id,
  source: "rss:coindesk.com",
  title: `Article ${id}`,
  url: `https://example.com/${id}`,
  text: `Text ${id}`,
  text_by: "publisher",
  published_at: new Date(Date.UTC(2026, 10, 30, 0, id)).toISOString(),
  first_seen_at: "2026-11-30T00:00:00Z",
  rating: null,
  ...over,
});
const page = (ids: number[], over: Partial<NewsPage> = {}): NewsPage => ({
  items: ids.map((id) => article(id)),
  next_cursor: null,
  updated_at: "2026-11-30T10:00:00Z",
  refreshing: false,
  ...over,
});
const allow = () => vi.mocked(requireAccess).mockResolvedValue({ ok: true, user: VIEWER });
const refuse = () => vi.mocked(requireAccess).mockResolvedValue({ ok: false, reason: "forbidden" });
const titles = () => screen.queryAllByRole("heading", { level: 2 }).map((h) => h.textContent);
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

afterEach(() => {
  vi.useRealTimers();
  vi.resetAllMocks();
});

describe("filters from outside", () => {
  it("keep only what the API accepts", () => {
    expect(cleanFilters({ asset: "BTC", source: " finnhub ", q: " etf\u0000 " })).toEqual({
      asset: "BTC",
      source: "finnhub",
      q: "etf",
    });
    expect(cleanFilters({ asset: "DOGE", source: ["a", "b"], q: "   ", other: "x" })).toEqual({});
    expect(cleanFilters({ q: "x".repeat(500) }).q).toHaveLength(200);
    expect(cleanFilters(null)).toEqual({});
  });

  it("link only to web addresses", () => {
    expect(webLink("https://example.com/a")).toBe("https://example.com/a");
    for (const url of ["javascript:alert(1)", "data:text/html,x", "//other.site", ""]) {
      expect(webLink(url)).toBeNull();
    }
  });
});

describe("folding in a fresh first page", () => {
  it("adds new articles, takes new versions and keeps older pages", () => {
    const summarised = article(2, { text: "Now summarised", text_by: "ai" });
    const merged = withFirstPage(
      { items: [article(2), article(1)], nextCursor: "c" },
      page([], { items: [article(3), summarised], next_cursor: "other" }),
    );
    expect(merged.items.map((i) => i.id)).toEqual([3, 2, 1]);
    expect(merged.items[1]?.text).toBe("Now summarised");
    expect(merged.nextCursor).toBe("c"); // the older end has not moved
  });

  it("starts again rather than hide a hole", () => {
    const merged = withFirstPage(
      { items: [article(1)], nextCursor: null },
      page([30, 29], { next_cursor: "n" }),
    );
    expect(merged).toEqual({ items: [article(30), article(29)], nextCursor: "n" });
  });
});

describe("the news page", () => {
  it("shows saved news with filters to a viewer", async () => {
    allow();
    vi.mocked(getNews).mockResolvedValue(page([2, 1]));
    vi.mocked(getNewsSources).mockResolvedValue(["finnhub", "rss:coindesk.com"]);
    render(await News({ searchParams: Promise.resolve({ asset: "ETH", q: "etf" }) }));
    expect(getNews).toHaveBeenCalledWith({ asset: "ETH", q: "etf" });
    expect(screen.getByLabelText("Asset")).toHaveValue("ETH");
    expect(screen.getByLabelText("Search words")).toHaveValue("etf");
    const source = screen.getByLabelText("Source");
    expect(within(source).getByRole("option", { name: "coindesk.com" })).toBeInTheDocument();
    expect(screen.getByText("Article 2")).toBeInTheDocument();
    expect(screen.getByText(/Only articles the AI has rated/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Clear filters" })).toHaveAttribute("href", "/news");
  });

  it("says so when the API does not answer", async () => {
    allow();
    vi.mocked(getNews).mockResolvedValue(null);
    vi.mocked(getNewsSources).mockResolvedValue(null);
    render(await News({ searchParams: Promise.resolve({}) }));
    expect(screen.getByText("News unavailable")).toBeInTheDocument();
  });

  it("reads nothing for someone without access, from the page or the action", async () => {
    refuse();
    render(await News({ searchParams: Promise.resolve({}) }));
    expect(screen.getByText("You do not have access to this page")).toBeInTheDocument();
    expect(await loadNews({}, null)).toBeNull();
    expect(getNews).not.toHaveBeenCalled();
  });

  it("refuses a page marker it did not write", async () => {
    allow();
    expect(await loadNews({}, "1; drop")).toBeNull();
    expect(await loadNews({}, 5)).toBeNull();
    expect(getNews).not.toHaveBeenCalled();
    await loadNews({ asset: "BTC", evil: 1 }, "1764500000000000.12");
    expect(getNews).toHaveBeenCalledWith({ asset: "BTC" }, "1764500000000000.12");
  });
});

describe("articles", () => {
  it("label who wrote the text and show it as plain text", () => {
    const hostile = '<img src=x onerror="alert(1)">';
    render(
      <NewsFeed
        filters={{}}
        initial={page([], {
          items: [
            article(2, {
              text: hostile,
              text_by: "ai",
              rating: { sentiment: 0.4, relevance: 0.8, assets: ["BTC"] },
            }),
            article(1, { url: "javascript:alert(1)" }),
          ],
        })}
      />,
    );
    expect(screen.getByText("AI summary")).toBeInTheDocument();
    expect(screen.getByText("From the publisher")).toBeInTheDocument();
    expect(screen.getByText(hostile)).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
    expect(screen.getByText(/AI rating: sentiment \+0\.40/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Article 2" });
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("link", { name: "Article 1" })).toBeNull();
  });

  it("loads more below, without repeating one, and survives a failure", async () => {
    allow();
    render(<NewsFeed filters={{ q: "etf" }} initial={page([3, 2], { next_cursor: "10.2" })} />);
    vi.mocked(getNews).mockResolvedValueOnce(null);
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Load more" })));
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load more");
    vi.mocked(getNews).mockResolvedValueOnce(page([2, 1]));
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Load more" })));
    expect(getNews).toHaveBeenLastCalledWith({ q: "etf" }, "10.2");
    expect(titles()).toEqual(["Article 3", "Article 2", "Article 1"]);
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("saved first, then refreshed", () => {
  const stale = () => page([1], { refreshing: true, updated_at: "2026-11-30T09:00:00Z" });
  const status = () => screen.getByRole("status").textContent;

  it("shows saved news at once, then the newer news", async () => {
    vi.useFakeTimers();
    allow();
    vi.mocked(getNews)
      .mockResolvedValueOnce(stale())
      .mockResolvedValue(page([2, 1]));
    render(<NewsFeed filters={{}} initial={stale()} />);
    expect(titles()).toEqual(["Article 1"]);
    expect(status()).toContain("Checking for newer news");
    await wait(POLL_MS);
    expect(titles()).toEqual(["Article 1"]); // still on the way
    await wait(POLL_MS);
    expect(titles()).toEqual(["Article 2", "Article 1"]);
    expect(status()).toBe("Last fetched from a news source: 2026-11-30 10:00 UTC.");
    await wait(POLL_MS * 5);
    expect(getNews).toHaveBeenCalledTimes(2);
  });

  it("keeps saved news and says so when the fetch fails", async () => {
    vi.useFakeTimers();
    allow();
    vi.mocked(getNews).mockResolvedValue({ ...stale(), refreshing: false });
    render(<NewsFeed filters={{}} initial={stale()} />);
    await wait(POLL_MS);
    expect(titles()).toEqual(["Article 1"]);
    expect(status()).toContain("did not work");
  });

  it("stops asking after a while", async () => {
    vi.useFakeTimers();
    allow();
    vi.mocked(getNews).mockResolvedValue(null);
    render(<NewsFeed filters={{}} initial={stale()} />);
    await wait(POLL_MS * (MAX_POLLS + 5));
    expect(getNews).toHaveBeenCalledTimes(MAX_POLLS);
    expect(status()).toContain("has not arrived yet");
    expect(titles()).toEqual(["Article 1"]);
  });

  it("asks for nothing when the news is fresh or the page is left", async () => {
    vi.useFakeTimers();
    allow();
    render(<NewsFeed filters={{}} initial={page([1])} />);
    render(<NewsFeed filters={{}} initial={stale()} />).unmount();
    await wait(POLL_MS * 3);
    expect(getNews).not.toHaveBeenCalled();
  });
});
