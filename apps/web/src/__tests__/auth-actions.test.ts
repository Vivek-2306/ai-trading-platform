import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { changePassword, login, logout } from "@/app/auth-actions";
import { logger } from "@/lib/logger";

const jar = { set: vi.fn(), delete: vi.fn() };
const incoming = { current: new Headers() };
vi.mock("next/headers", () => ({
  headers: async () => incoming.current,
  cookies: async () => ({ ...jar, get: () => undefined }),
}));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));
vi.mock("next/navigation", () => ({
  redirect: (to: string) => {
    throw new Error(`redirect:${to}`);
  },
}));

const form = (fields: Record<string, string>) => {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) data.set(name, value);
  return data;
};
const SECRET = "a very secret passphrase";
const credentials = { username: "boss", password: SECRET, next: "/signals" };
const signedIn = (mustChange = false) => ({
  token: "t".repeat(43),
  expires_at: "2027-01-08T00:00:00Z",
  user: {
    username: "boss",
    role: "super_admin",
    permissions: [],
    must_change_password: mustChange,
  },
});

let calls: { path: string; headers: Headers; body: string }[] = [];
function api(status: number, body: unknown = {}, headers: Record<string, string> = {}) {
  calls = [];
  vi.stubGlobal("fetch", async (request: Request) => {
    calls.push({
      path: new URL(request.url).pathname,
      headers: request.headers,
      body: await request.text(),
    });
    return new Response(status === 204 ? null : JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json", ...headers },
    });
  });
}

beforeEach(() => {
  incoming.current = new Headers({ "x-forwarded-proto": "https", "x-forwarded-for": "9.9.9.9" });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  jar.set.mockReset();
  jar.delete.mockReset();
});

describe("login", () => {
  it("keeps the session in a cookie scripts cannot read, then returns to the page", async () => {
    api(200, signedIn());
    await expect(login({}, form(credentials))).rejects.toThrow("redirect:/signals");
    expect(jar.set).toHaveBeenCalledWith("aitp_session", "t".repeat(43), {
      httpOnly: true,
      sameSite: "lax",
      secure: true,
      path: "/",
      expires: new Date("2027-01-08T00:00:00Z"),
    });
    expect(calls[0]?.headers.get("x-client-ip")).toBe("9.9.9.9");
  });

  it("does not mark the cookie Secure over plain HTTP, where it would be dropped", async () => {
    incoming.current = new Headers({ "x-forwarded-proto": "http" });
    api(200, signedIn());
    await expect(login({}, form(credentials))).rejects.toThrow("redirect:");
    expect(jar.set.mock.calls[0]?.[2]).toMatchObject({ secure: false, httpOnly: true });
  });

  it("never sends the visitor to another site", async () => {
    api(200, signedIn());
    await expect(login({}, form({ ...credentials, next: "//evil.example" }))).rejects.toThrow(
      /^redirect:\/$/,
    );
  });

  it("goes to the change page with a temporary password", async () => {
    api(200, signedIn(true));
    await expect(login({}, form(credentials))).rejects.toThrow("redirect:/change-password");
  });

  it.each([
    [401, {}, "Wrong username or password."],
    [429, { "retry-after": "600" }, "Too many attempts. Wait about 10 minutes"],
    [503, {}, "Sign-in is unavailable"],
    [500, {}, "Sign-in is unavailable"],
  ] as const)("explains a %i and sets no cookie", async (status, headers, message) => {
    api(status, { error: {} }, headers);
    const state = await login({}, form(credentials));
    expect(state.error).toContain(message);
    expect(state.username).toBe("boss");
    expect(JSON.stringify(state)).not.toContain(SECRET);
    expect(jar.set).not.toHaveBeenCalled();
  });

  it("does not log the password when the API cannot be reached", async () => {
    const warn = vi.spyOn(logger, "warn");
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("fetch failed");
    });
    expect((await login({}, form(credentials))).error).toContain("unavailable");
    expect(JSON.stringify(warn.mock.calls)).not.toContain(SECRET);
  });

  it("checks the fields before calling the API", async () => {
    api(200, signedIn());
    for (const fields of [
      { username: "", password: SECRET },
      { username: "boss", password: "" },
      { username: "boss", password: "x".repeat(200) },
    ]) {
      expect((await login({}, form(fields))).error).toBeDefined();
    }
    expect(calls).toHaveLength(0);
  });
});

describe("logout", () => {
  it("ends the session on the server and forgets the cookie", async () => {
    api(204);
    await expect(logout()).rejects.toThrow("redirect:/login");
    expect(calls[0]?.path).toBe("/auth/logout");
    expect(jar.delete).toHaveBeenCalledWith("aitp_session");
  });

  it.each([500, 503])("notes that the server may still hold the session after %i", async (code) => {
    const warn = vi.spyOn(logger, "warn");
    api(code, {});
    await expect(logout()).rejects.toThrow("redirect:/login");
    expect(warn).toHaveBeenCalledWith({ status: code }, "logout_not_confirmed");
    expect(jar.delete).toHaveBeenCalledWith("aitp_session");
  });

  it("forgets the cookie even when the API is down", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("fetch failed");
    });
    await expect(logout()).rejects.toThrow("redirect:/login");
    expect(jar.delete).toHaveBeenCalledWith("aitp_session");
  });
});

describe("changePassword", () => {
  const fields = {
    current_password: "old temporary one",
    new_password: SECRET,
    confirm_password: SECRET,
  };

  it("changes it and goes home", async () => {
    api(204);
    await expect(changePassword({}, form(fields))).rejects.toThrow(/^redirect:\/$/);
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      current_password: "old temporary one",
      new_password: SECRET,
    });
  });

  it("does not call the API when the two new passwords differ", async () => {
    api(204);
    const state = await changePassword({}, form({ ...fields, confirm_password: "other" }));
    expect(state.error).toContain("differ");
    expect(calls).toHaveLength(0);
  });

  it("shows why the API refused", async () => {
    api(400, { error: { message: "That password is too easy to guess." } });
    expect((await changePassword({}, form(fields))).error).toBe(
      "That password is too easy to guess.",
    );
  });

  it("goes to sign-in when the session is over", async () => {
    api(401, { error: {} });
    await expect(changePassword({}, form(fields))).rejects.toThrow("redirect:/login");
  });
});
