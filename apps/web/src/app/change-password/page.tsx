import { redirect } from "next/navigation";
import { AccessNotice } from "@/components/access-notice";
import { PasswordForm } from "@/components/password-form";
import { Card } from "@/components/ui/card";
import { getSession } from "@/lib/session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Change password · AI Trading Platform" };

export default async function ChangePasswordPage() {
  const session = await getSession();
  if (session.state === "signed_out") redirect("/login");
  if (session.state === "unavailable") return <AccessNotice reason="unavailable" />;
  return (
    <div className="mx-auto w-full max-w-sm pt-4 sm:pt-8">
      <Card>
        <h1 className="text-2xl font-semibold tracking-tight">Change password</h1>
        <p className="mt-1 text-sm text-muted">
          {session.user.must_change_password
            ? "Your password is temporary. Set your own to continue."
            : "Your other signed-in devices will be signed out."}
        </p>
        <PasswordForm username={session.user.username} />
      </Card>
    </div>
  );
}
