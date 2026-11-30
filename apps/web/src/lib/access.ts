/** Rules shared by the proxy, the server code and the pages. No server-only imports here.
 * The API enforces every permission itself; these only decide what to show and where to go. */

export const SESSION_COOKIE = "aitp_session";

export type Permission = "market:read" | "portfolio:read" | "risk:operate" | "users:manage";

export type Me = {
  username: string;
  role: string;
  permissions: string[];
  /** True: only the password can be changed until it is. */
  must_change_password: boolean;
};

export const ROLE_LABEL: Record<string, string> = {
  super_admin: "Super admin",
  admin: "Admin",
  viewer: "Viewer",
};

export const can = (user: Me | null, permission: Permission): boolean =>
  user?.permissions.includes(permission) ?? false;

const TOKEN = /^[A-Za-z0-9_-]{20,128}$/;

/** The cookie's value, only if it could be a session token (it goes into a request header). */
export const usableToken = (value: string | undefined): string | null =>
  value && TOKEN.test(value) ? value : null;

/** Where to go after signing in: a page of this site, never another address. */
export function safeNext(value: unknown): string {
  if (typeof value !== "string" || value.length > 512) return "/";
  if (!value.startsWith("/") || value.startsWith("//") || value.includes("\\")) return "/";
  if ([...value].some((c) => c.charCodeAt(0) < 32 || c.charCodeAt(0) === 127)) return "/";
  const url = new URL(value, "http://site.invalid");
  if (url.origin !== "http://site.invalid") return "/";
  // "/.//other.site" is local as written but becomes "//other.site" once the dots are
  // resolved, and the browser reads that as another site. So check, and return, the result.
  if (url.pathname.startsWith("//")) return "/";
  if (url.pathname === "/login" || url.pathname.startsWith("/api/")) return "/";
  return `${url.pathname}${url.search}${url.hash}`;
}

/** Whether the visitor reached the site over HTTPS (as reported by the server in front). */
export const isHttps = (headers: Headers): boolean =>
  headers.get("x-forwarded-proto")?.split(",")[0]?.trim() === "https";

/** The visitor's address, to slow down password guessing. The nearest server appends it
 * last, so earlier entries (which the visitor can invent) are ignored. */
export const clientAddress = (headers: Headers): string | null =>
  headers.get("x-forwarded-for")?.split(",").at(-1)?.trim() || null;
