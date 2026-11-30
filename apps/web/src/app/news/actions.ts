"use server";

import { getNews } from "@/lib/api";
import { cleanFilters, type NewsPage } from "@/lib/news";
import { requireAccess } from "@/lib/session";

const CURSOR = /^\d{1,20}\.\d{1,19}$/;

/** Another read of the saved news: more of it, or the newest again after a refresh. It checks
 * access itself, because a server action can be called without opening the page. */
export async function loadNews(filters: unknown, before: unknown): Promise<NewsPage | null> {
  const access = await requireAccess("market:read");
  if (!access.ok) return null;
  if (before !== null && (typeof before !== "string" || !CURSOR.test(before))) return null;
  return getNews(cleanFilters(filters), before ?? undefined);
}
