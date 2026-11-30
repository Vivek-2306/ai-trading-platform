import { describe, expect, it } from "vitest";
import { can, clientAddress, isHttps, safeNext, usableToken } from "@/lib/access";
import { SUPER_ADMIN, VIEWER } from "./session-mock";

describe("safeNext", () => {
  it.each(["/", "/signals", "/charts?instrument=2&timeframe=1d", "/backtests/7"])(
    "keeps the local page %s",
    (path) => expect(safeNext(path)).toBe(path),
  );

  it.each([
    "https://evil.example",
    "//evil.example",
    // Local as written, another site once the dots are resolved.
    "/.//evil.example",
    "/a/..//evil.example",
    "/%2e//evil.example",
    "/%2E%2E//evil.example",
    "/././/evil.example/phish?x=1",
    "/\\evil.example",
    "\\\\evil.example",
    "javascript:alert(1)",
    "signals",
    "/\tevil",
    "/a\r\nSet-Cookie: x=1",
    "/login",
    "/login?next=/signals",
    "/api/data/stream?symbol=BTC/USDT",
    `/${"a".repeat(600)}`,
    "",
    null,
    undefined,
    ["/signals"],
  ])("replaces %j with the home page", (value) => expect(safeNext(value)).toBe("/"));
});

describe("safeNext normalises", () => {
  it("returns the path with its dots resolved", () => {
    expect(safeNext("/a/../signals?x=1#top")).toBe("/signals?x=1#top");
  });
});

describe("usableToken", () => {
  it("accepts a token and nothing that could break a header", () => {
    expect(usableToken("A".repeat(43))).toBe("A".repeat(43));
    for (const bad of ["", "short", `${"A".repeat(30)}\r\nx: 1`, "a b".repeat(20), undefined]) {
      expect(usableToken(bad)).toBeNull();
    }
  });
});

describe("what the server in front reports", () => {
  it("reads HTTPS from the first value", () => {
    expect(isHttps(new Headers({ "x-forwarded-proto": "https" }))).toBe(true);
    expect(isHttps(new Headers({ "x-forwarded-proto": "https, http" }))).toBe(true);
    expect(isHttps(new Headers({ "x-forwarded-proto": "http" }))).toBe(false);
    expect(isHttps(new Headers())).toBe(false);
  });

  it("takes the address the nearest server added, not one the visitor sent", () => {
    expect(clientAddress(new Headers({ "x-forwarded-for": "1.2.3.4, 10.0.0.9" }))).toBe("10.0.0.9");
    expect(clientAddress(new Headers())).toBeNull();
  });
});

describe("can", () => {
  it("is false when signed out or not permitted", () => {
    expect(can(null, "market:read")).toBe(false);
    expect(can(VIEWER, "portfolio:read")).toBe(false);
    expect(can(SUPER_ADMIN, "users:manage")).toBe(true);
  });
});
