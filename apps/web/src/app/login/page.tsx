import { redirect } from "next/navigation";
import { LoginForm } from "@/components/login-form";
import { Card } from "@/components/ui/card";
import { safeNext } from "@/lib/access";
import { getSession } from "@/lib/session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Sign in · AI Trading Platform" };

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ next?: string }>;
}) {
  const next = safeNext((await searchParams).next);
  if ((await getSession()).state === "signed_in") redirect(next);
  return (
    <div className="mx-auto w-full max-w-sm pt-6 sm:pt-12">
      <Card>
        <h1 className="text-2xl font-semibold tracking-tight">Sign in</h1>
        <p className="mt-1 text-sm text-muted">
          Accounts are created by an administrator. There is no sign-up.
        </p>
        <LoginForm next={next} />
      </Card>
    </div>
  );
}
