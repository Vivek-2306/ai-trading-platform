import { afterEach, describe, expect, it, vi } from "vitest";
import { getSession, requireAccess, sessionToken } from "@/lib/session";
import { SUPER_ADMIN, VIEWER } from "./session-mock";

const jar = { token: "t".repeat(43) as string | undefined };
vi.mock("next/headers", () => ({
  headers: async () => new Headers({ "x-request-id": "req-1" }),
  cookies: async () => ({
    get: () => (jar.token === undefined ? undefined : { value: jar.token }),
  }),
}));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect:${to}`);
  },
}));
// React's cache only does something inside a server render.
vi.mock("react", async (original) => ({
  ...(await original<typeof import("react")>()),
  cache: <T>(fn: T) => fn,
}));

const answer = (body: unknown, status = 200) => {
  const calls: Request[] = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    calls.push(request);
    return new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  });
  return calls;
};

afterEach(() => {
  vi.unstubAllGlobals();
  jar.token = "t".repeat(43);
});

describe("getSession", () => {
  it("asks the API who the cookie belongs to", async () => {
    const calls = answer(SUPER_ADMIN);
    expect(await getSession()).toEqual({ state: "signed_in", user: SUPER_ADMIN });
    expect(new URL(calls[0]?.url ?? "").pathname).toBe("/auth/me");
    expect(calls[0]?.headers.get("authorization")).toBe(`Bearer ${"t".repeat(43)}`);
  });

  it("is signed out without a cookie, without calling the API", async () => {
    const calls = answer(SUPER_ADMIN);
    jar.token = undefined;
    expect(await getSession()).toEqual({ state: "signed_out" });
    expect(await sessionToken()).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("is signed out when the API says the session is over", async () => {
    answer({ error: {} }, 401);
    expect(await getSession()).toEqual({ state: "signed_out" });
  });

  it("does not guess when the API fails", async () => {
    answer({ error: {} }, 500);
    expect(await getSession()).toEqual({ state: "unavailable" });
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("fetch failed");
    });
    expect(await getSession()).toEqual({ state: "unavailable" });
  });
});

describe("requireAccess", () => {
  it("lets a permitted user in", async () => {
    answer(SUPER_ADMIN);
    expect(await requireAccess("users:manage")).toEqual({ ok: true, user: SUPER_ADMIN });
  });

  it("refuses a role without the permission", async () => {
    answer(VIEWER);
    expect(await requireAccess("portfolio:read")).toEqual({ ok: false, reason: "forbidden" });
  });

  it("shows nothing when sign-in cannot be checked", async () => {
    answer({}, 500);
    expect(await requireAccess("market:read")).toEqual({ ok: false, reason: "unavailable" });
  });

  it("redirects when signed out", async () => {
    answer({}, 401);
    await expect(requireAccess("market:read")).rejects.toThrow("redirect:/login");
  });

  it("redirects a temporary password to the change page, even for a super admin", async () => {
    answer({ ...SUPER_ADMIN, must_change_password: true });
    await expect(requireAccess("market:read")).rejects.toThrow("redirect:/change-password");
  });
});
