import { AccessNotice } from "@/components/access-notice";
import { Card } from "@/components/ui/card";
import { UsersManager } from "@/components/users-manager";
import { getUsers } from "@/lib/api";
import { requireAccess } from "@/lib/session";

export const dynamic = "force-dynamic";
export const metadata = { title: "Users · AI Trading Platform" };

export default async function UsersPage() {
  const access = await requireAccess("users:manage");
  if (!access.ok) return <AccessNotice reason={access.reason} />;
  const users = await getUsers();
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Users</h1>
        <p className="mt-1 text-muted">
          Who can sign in, and what they may do. Accounts are disabled, never deleted.
        </p>
      </div>
      {users === null ? (
        <Card>
          <p className="text-sm text-muted">The API did not answer.</p>
        </Card>
      ) : (
        <UsersManager users={users} yourself={access.user.username} />
      )}
    </div>
  );
}
