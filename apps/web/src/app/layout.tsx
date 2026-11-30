import type { Metadata, Viewport } from "next";
import { ThemeProvider } from "next-themes";
import type { ReactNode } from "react";
import { AppShell } from "@/components/app-shell";
import { getSession } from "@/lib/session";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI Trading Platform",
  description: "AI-powered trading research and signals",
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, viewportFit: "cover" };

export default async function RootLayout({ children }: { children: ReactNode }) {
  const session = await getSession();
  return (
    <html lang="en" suppressHydrationWarning>
      <body>
        <ThemeProvider attribute="class" defaultTheme="dark" enableSystem={false}>
          <AppShell user={session.state === "signed_in" ? session.user : null}>{children}</AppShell>
        </ThemeProvider>
      </body>
    </html>
  );
}
