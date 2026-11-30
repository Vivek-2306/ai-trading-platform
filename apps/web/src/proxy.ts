import { type NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE, usableToken } from "@/lib/access";
import { env } from "@/lib/env";
import { logger } from "@/lib/logger";
import { apiTarget, PUBLIC_API_PATHS, safeRequestId } from "@/lib/proxy-target";

/**
 * Runs for every request: gives it a request ID, logs it, sends visitors without a session to
 * the sign-in page, and forwards the few allowed /api/* paths to the backend with the same ID
 * so one request can be followed across both logs.
 *
 * Having a session cookie is only a first check: each page asks the API whether the session is
 * good, and the API enforces every permission itself.
 */
export function proxy(request: NextRequest) {
  const requestId = safeRequestId(request.headers.get("x-request-id"));
  const headers = new Headers(request.headers);
  headers.set("x-request-id", requestId);

  const { pathname } = request.nextUrl;
  logger.info({ request_id: requestId, method: request.method, path: pathname }, "request");

  const token = usableToken(request.cookies.get(SESSION_COOKIE)?.value);
  let response: NextResponse;
  if (pathname.startsWith("/api/")) {
    const target = apiTarget(pathname, env().API_URL, request.nextUrl.search);
    const open = PUBLIC_API_PATHS.has(pathname.slice("/api".length));
    if (!target) {
      response = NextResponse.json({ error: "not_found" }, { status: 404 });
    } else if (!open && !token) {
      response = NextResponse.json({ error: "unauthorized" }, { status: 401 });
    } else {
      // The API gets no cookies or caller-supplied credentials or forwarding headers: only
      // the session from our own cookie, and only where it is needed.
      for (const name of [
        "cookie",
        "authorization",
        "x-client-ip",
        "x-forwarded-for",
        "x-forwarded-host",
      ]) {
        headers.delete(name);
      }
      if (!open && token) headers.set("authorization", `Bearer ${token}`);
      response = NextResponse.rewrite(target, { request: { headers } });
    }
  } else if (!token && pathname !== "/login") {
    const login = request.nextUrl.clone();
    login.pathname = "/login";
    login.search = "";
    const wanted = `${pathname}${request.nextUrl.search}`;
    if (wanted !== "/") login.searchParams.set("next", wanted);
    response = NextResponse.redirect(login);
  } else {
    response = NextResponse.next({ request: { headers } });
  }
  response.headers.set("x-request-id", requestId);
  return response;
}

export const config = {
  // Skip static assets.
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
