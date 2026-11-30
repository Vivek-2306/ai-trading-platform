import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { manageUsers } from "@/app/users/actions";
import UsersPage from "@/app/users/page";
import { UsersManager } from "@/components/users-manager";
import type { Account } from "@/lib/api";
import { getUsers } from "@/lib/api";
import { requireAccess } from "@/lib/session";
import { SUPER_ADMIN } from "./session-mock";

const post = vi.fn();
const patch = vi.fn();
vi.mock("@/lib/api", () => ({
  getUsers: vi.fn(),
  serverApi: async () => ({ POST: post, PATCH: patch }),
}));
vi.mock("@/lib/session", () => ({ requireAccess: vi.fn() }));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));

const account = (over: Partial<Account>): Account => ({
  username: "watcher",
  role: "viewer",
  is_active: true,
  must_change_password: false,
  created_at: "2026-11-30T00:00:00Z",
  last_login_at: null,
  ...over,
});
const USERS = [account({ username: "boss", role: "super_admin" }), account({})];

const allow = () => vi.mocked(requireAccess).mockResolvedValue({ ok: true, user: SUPER_ADMIN });
const refuse = () => vi.mocked(requireAccess).mockResolvedValue({ ok: false, reason: "forbidden" });
const form = (fields: Record<string, string>) => {
  const data = new FormData();
  for (const [name, value] of Object.entries(fields)) data.set(name, value);
  return data;
};
const ok = (data: unknown) => ({ data, response: new Response(null, { status: 200 }) });

afterEach(() => vi.resetAllMocks());

describe("users page", () => {
  it("lists accounts for a super admin, without controls for their own", async () => {
    allow();
    vi.mocked(getUsers).mockResolvedValue(USERS);
    render(await UsersPage());
    const own = screen.getByRole("group", { name: "boss" });
    expect(within(own).getByText("This is you.")).toBeInTheDocument();
    expect(within(own).queryByRole("button")).toBeNull();
    const other = screen.getByRole("group", { name: "watcher" });
    for (const name of ["Save role", "Disable", "Reset password"]) {
      expect(within(other).getByRole("button", { name })).toBeInTheDocument();
    }
  });

  it("shows nothing about accounts to other roles", async () => {
    refuse();
    render(await UsersPage());
    expect(screen.getByText("You do not have access to this page")).toBeInTheDocument();
    expect(getUsers).not.toHaveBeenCalled();
  });

  it("asks before disabling someone", () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(<UsersManager users={USERS} yourself="boss" />);
    fireEvent.click(screen.getByRole("button", { name: "Disable" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("Disable watcher"));
  });
});

describe("manageUsers", () => {
  it("does nothing for someone who may not manage users", async () => {
    refuse();
    const state = await manageUsers({}, form({ intent: "reset", username: "boss" }));
    expect(state.error).toContain("not allowed");
    expect(post).not.toHaveBeenCalled();
    expect(patch).not.toHaveBeenCalled();
  });

  it("returns a new user's temporary password once", async () => {
    allow();
    post.mockResolvedValue(ok({ user: account({ username: "new" }), temporary_password: "abc" }));
    const state = await manageUsers(
      {},
      form({ intent: "create", username: "new", role: "viewer" }),
    );
    expect(state.secret).toEqual({ username: "new", password: "abc" });
    expect(post.mock.calls[0]?.[0]).toBe("/users");
  });

  it.each([
    [{ intent: "disable", username: "watcher" }, { is_active: false }],
    [{ intent: "enable", username: "watcher" }, { is_active: true }],
    [{ intent: "role", username: "watcher", role: "admin" }, { role: "admin" }],
  ])("sends %o as one change", async (fields, body) => {
    allow();
    patch.mockResolvedValue(ok(account({})));
    const state = await manageUsers({}, form(fields));
    expect(state.notice).toContain("Saved");
    expect(patch.mock.calls[0]?.[1]).toMatchObject({
      body,
      params: { path: { username: "watcher" } },
    });
  });

  it("shows the API's reason when it refuses", async () => {
    allow();
    patch.mockResolvedValue({
      error: { error: { message: "This is the only active super admin: it cannot be removed." } },
      response: new Response(null, { status: 400 }),
    });
    const state = await manageUsers({}, form({ intent: "disable", username: "boss" }));
    expect(state.error).toContain("only active super admin");
  });

  it.each<Record<string, string>>([
    { intent: "create", username: "x", role: "owner" },
    { intent: "role", username: "x", role: "" },
    { intent: "delete", username: "x" },
    { intent: "disable", username: "" },
  ])("refuses the odd request %o without calling the API", async (fields) => {
    allow();
    expect((await manageUsers({}, form(fields))).error).toBeDefined();
    expect(post).not.toHaveBeenCalled();
    expect(patch).not.toHaveBeenCalled();
  });
});
