import {
  Activity,
  CandlestickChart,
  Compass,
  FlaskConical,
  LayoutDashboard,
  LogOut,
  Newspaper,
  NotebookPen,
  UserRound,
  Users,
} from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { logout } from "@/app/auth-actions";
import { ThemeToggle } from "@/components/theme-toggle";
import { can, type Me, type Permission, ROLE_LABEL } from "@/lib/access";

const NAV: { href: string; label: string; icon: typeof Activity; needs: Permission }[] = [
  { href: "/", label: "Overview", icon: LayoutDashboard, needs: "market:read" },
  { href: "/charts", label: "Charts", icon: CandlestickChart, needs: "market:read" },
  { href: "/signals", label: "Signals", icon: Compass, needs: "market:read" },
  { href: "/news", label: "News", icon: Newspaper, needs: "market:read" },
  { href: "/backtests", label: "Backtests", icon: FlaskConical, needs: "market:read" },
  { href: "/paper", label: "Paper", icon: NotebookPen, needs: "portfolio:read" },
  { href: "/status", label: "Status", icon: Activity, needs: "market:read" },
];

const ICON_LINK =
  "inline-flex min-h-11 min-w-11 items-center justify-center gap-2 rounded-xl text-muted hover:text-foreground focus-visible:outline-2 focus-visible:outline-accent";

/** Top bar on every size; the nav is a bottom bar below desktop width: seven links. `user` is null
 * when signed out. Only the links a role may use are shown (the pages and API check again). */
export function AppShell({ user, children }: { user: Me | null; children: ReactNode }) {
  const active = user && !user.must_change_password ? user : null;
  const nav = NAV.filter((item) => can(active, item.needs));
  return (
    <div className="mx-auto flex min-h-dvh w-full max-w-5xl flex-col px-4 pb-[calc(6rem+env(safe-area-inset-bottom))] lg:pb-8">
      <header className="glass sticky top-3 z-10 mt-3 flex items-center justify-between gap-2 rounded-2xl px-4 py-2">
        <Link href="/" className="whitespace-nowrap font-semibold tracking-tight">
          AI Trading <span className="text-accent max-sm:sr-only">Platform</span>
        </Link>
        {nav.length > 0 && (
          <nav aria-label="Main" className="hidden items-center gap-1 lg:flex">
            {nav.map(({ href, label }) => (
              <Link
                key={href}
                href={href}
                className="rounded-lg px-2 py-2 text-sm text-muted hover:text-foreground"
              >
                {label}
              </Link>
            ))}
          </nav>
        )}
        <div className="flex items-center gap-1">
          {can(active, "users:manage") && (
            <Link href="/users" className={ICON_LINK} aria-label="Users" title="Users">
              <Users size={18} />
            </Link>
          )}
          {user && (
            <>
              <Link
                href="/change-password"
                className={ICON_LINK}
                aria-label={`Account: ${user.username}, ${ROLE_LABEL[user.role] ?? user.role}. Change password`}
                title={`${user.username} · ${ROLE_LABEL[user.role] ?? user.role}`}
              >
                <UserRound size={18} />
              </Link>
              <form action={logout}>
                <button type="submit" className={ICON_LINK} aria-label="Sign out" title="Sign out">
                  <LogOut size={18} />
                </button>
              </form>
            </>
          )}
          <ThemeToggle />
        </div>
      </header>
      <main className="flex-1 py-6">{children}</main>
      {nav.length > 0 && (
        <nav
          aria-label="Main"
          className="glass fixed inset-x-3 bottom-3 z-10 flex justify-around rounded-2xl p-1 lg:hidden"
        >
          {nav.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              className="flex min-h-12 min-w-0 flex-1 flex-col items-center justify-center gap-0.5 rounded-xl text-[0.625rem] text-muted max-[22.4em]:text-[0.5625rem] max-[22.4em]:tracking-tighter sm:text-xs"
            >
              <Icon size={18} />
              {label}
            </Link>
          ))}
        </nav>
      )}
    </div>
  );
}
