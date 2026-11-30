// @vitest-environment node
import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";
import { proxy } from "@/proxy";

const TOKEN = "t".repeat(43);

function visit(path: string, headers: Record<string, string> = {}) {
  return proxy(new NextRequest(`http://localhost:3000${path}`, { headers }));
}
const signedIn = { cookie: `aitp_session=${TOKEN}` };
/** The headers the rewritten request will carry to the API. */
const forwarded = (response: Response, name: string) =>
  response.headers.get(`x-middleware-request-${name}`);

describe("proxy: pages", () => {
  it("sends a visitor without a session to sign in, remembering the page", () => {
    const response = visit("/charts?instrument=2");
    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toBe(
      "http://localhost:3000/login?next=%2Fcharts%3Finstrument%3D2",
    );
    expect(visit("/").headers.get("location")).toBe("http://localhost:3000/login");
  });

  it.each(["/", "/signals", "/paper", "/users", "/status", "/change-password"])(
    "does not show %s without a session",
    (path) => expect(visit(path).status).toBe(307),
  );

  it("does not accept a cookie that cannot be a token", () => {
    expect(visit("/signals", { cookie: "aitp_session=nope" }).status).toBe(307);
  });

  it("lets the sign-in page and visitors with a session through", () => {
    expect(visit("/login").headers.get("location")).toBeNull();
    expect(visit("/login", signedIn).headers.get("location")).toBeNull();
    expect(visit("/signals", signedIn).headers.get("location")).toBeNull();
  });
});

describe("proxy: /api", () => {
  it("keeps health and version open, without passing any credential on", () => {
    const response = visit("/api/health", { ...signedIn, authorization: "Bearer stolen" });
    expect(response.headers.get("x-middleware-rewrite")).toContain("/health");
    expect(forwarded(response, "authorization")).toBeNull();
    expect(forwarded(response, "cookie")).toBeNull();
  });

  it("refuses the live stream without a session", () => {
    const response = visit("/api/data/stream?symbol=BTC/USDT", {
      authorization: `Bearer ${TOKEN}`,
    });
    expect(response.status).toBe(401);
    expect(response.headers.get("x-middleware-rewrite")).toBeNull();
  });

  it("signs the live stream with the cookie's session only", () => {
    const response = visit("/api/data/stream?symbol=BTC/USDT", {
      ...signedIn,
      authorization: "Bearer someone-else",
      "x-client-ip": "6.6.6.6",
    });
    expect(forwarded(response, "authorization")).toBe(`Bearer ${TOKEN}`);
    expect(forwarded(response, "cookie")).toBeNull();
    expect(forwarded(response, "x-client-ip")).toBeNull();
  });

  it.each(["/api/auth/login", "/api/users", "/api/signals", "/api/paper/results"])(
    "never forwards %s, even with a session",
    (path) => expect(visit(path, signedIn).status).toBe(404),
  );
});
