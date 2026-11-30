import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AccessNotice } from "@/components/access-notice";
import { AppShell } from "@/components/app-shell";
import { RiskPlan } from "@/components/signal-card";
import type { Signal } from "@/lib/api";
import { SUPER_ADMIN, VIEWER } from "./session-mock";

vi.mock("@/app/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("@/components/theme-toggle", () => ({ ThemeToggle: () => null }));

const links = () => {
  const nav = screen.queryAllByRole("navigation", { name: "Main" })[0];
  return nav
    ? within(nav)
        .getAllByRole("link")
        .map((link) => link.textContent)
    : [];
};

describe("AppShell", () => {
  it("shows no navigation or account controls when signed out", () => {
    render(<AppShell user={null}>page</AppShell>);
    expect(links()).toEqual([]);
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
  });

  it("gives a super admin everything", () => {
    render(<AppShell user={SUPER_ADMIN}>page</AppShell>);
    expect(links()).toEqual([
      "Overview",
      "Charts",
      "Signals",
      "News",
      "Backtests",
      "Paper",
      "Status",
    ]);
    expect(screen.getByRole("link", { name: "Users" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });

  it("hides the portfolio and users from a viewer", () => {
    render(<AppShell user={VIEWER}>page</AppShell>);
    expect(links()).not.toContain("Paper");
    expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
    expect(screen.getByRole("link", { name: /Account: watcher, Viewer/ })).toBeInTheDocument();
  });

  it("offers only sign out while the password is temporary", () => {
    render(<AppShell user={{ ...SUPER_ADMIN, must_change_password: true }}>page</AppShell>);
    expect(links()).toEqual([]);
    expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
  });
});

describe("what a viewer sees of a plan", () => {
  it("shows the prices without size or amounts", () => {
    const signal = {
      stale: false,
      risk: {
        plan: { entry: "100", stop: "97", target: "106", risk_reward: "2.00" },
        size: null,
      },
    } as unknown as Signal;
    render(<RiskPlan signal={signal} />);
    expect(screen.getByText("Stop-loss")).toBeInTheDocument();
    expect(screen.queryByText("Size")).toBeNull();
    expect(screen.queryByText("Risking")).toBeNull();
  });
});

describe("AccessNotice", () => {
  it("tells forbidden apart from unavailable", () => {
    render(
      <>
        <AccessNotice reason="forbidden" />
        <AccessNotice reason="unavailable" />
      </>,
    );
    expect(screen.getByText("You do not have access to this page")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Check the system status" })).toBeInTheDocument();
  });
});
