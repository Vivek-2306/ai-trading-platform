import { createApiClient } from "@aitp/api-client";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import { can, type Me, type Permission, SESSION_COOKIE, usableToken } from "@/lib/access";
import { env } from "@/lib/env";
import { logger } from "@/lib/logger";
import { safeRequestId } from "@/lib/proxy-target";

/** The signed-in browser's token, read on the server only. */
export async function sessionToken(): Promise<string | null> {
  return usableToken((await cookies()).get(SESSION_COOKIE)?.value);
}

/** Headers for a call to the API made for the current visitor. */
export async function apiHeaders(): Promise<Record<string, string>> {
  const [token, incoming] = await Promise.all([sessionToken(), headers()]);
  return {
    "x-request-id": safeRequestId(incoming.get("x-request-id")),
    ...(token ? { authorization: `Bearer ${token}` } : {}),
  };
}

export type Session =
  | { state: "signed_in"; user: Me }
  | { state: "signed_out" }
  /** There is a session cookie, but the API could not say whether it is still good. */
  | { state: "unavailable" };

async function readSession(): Promise<Session> {
  if (!(await sessionToken())) return { state: "signed_out" };
  try {
    const { data, response } = await createApiClient(env().API_URL).GET("/auth/me", {
      cache: "no-store",
      headers: await apiHeaders(),
      signal: AbortSignal.timeout(6000),
    });
    if (response.status === 401) return { state: "signed_out" };
    return data ? { state: "signed_in", user: data } : { state: "unavailable" };
  } catch (error) {
    logger.warn({ err: String(error) }, "session_check_unavailable");
    return { state: "unavailable" };
  }
}

/** Asked once per page render, however many parts of the page need it. */
export const getSession = cache(readSession);

export type Access = { ok: true; user: Me } | { ok: false; reason: "forbidden" | "unavailable" };

/** Every page calls this itself (a layout is not re-run on each navigation). Sends visitors
 * who are signed out to the sign-in page, and those with a temporary password to change it. */
export async function requireAccess(permission: Permission): Promise<Access> {
  const session = await getSession();
  if (session.state === "signed_out") redirect("/login");
  if (session.state === "unavailable") return { ok: false, reason: "unavailable" };
  if (session.user.must_change_password) redirect("/change-password");
  return can(session.user, permission)
    ? { ok: true, user: session.user }
    : { ok: false, reason: "forbidden" };
}
