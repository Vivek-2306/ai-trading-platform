"use client";

import { type FormEvent, useActionState } from "react";
import { manageUsers, type UsersState } from "@/app/users/actions";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Field, SelectField } from "@/components/ui/field";
import { ROLE_LABEL } from "@/lib/access";
import type { Account } from "@/lib/api";

const roleOptions = Object.entries(ROLE_LABEL).map(([value, label]) => (
  <option key={value} value={value}>
    {label}
  </option>
));

const ask = (question: string) => (event: FormEvent) => {
  if (!window.confirm(question)) event.preventDefault();
};

type Props = { users: Account[]; yourself: string };

export function UsersManager({ users, yourself }: Props) {
  const [state, action, pending] = useActionState<UsersState, FormData>(manageUsers, {});
  return (
    <div className="space-y-4">
      {state.error && (
        <p role="alert" className="glass rounded-2xl border border-bad/50 bg-bad/10 p-4 text-sm">
          {state.error}
        </p>
      )}
      {state.notice && (
        <div role="status" className="glass rounded-2xl p-4 text-sm">
          <p className="font-medium">{state.notice}</p>
          {state.secret && (
            <>
              <p className="mt-2">
                Temporary password for <strong>{state.secret.username}</strong>:
              </p>
              <code className="mt-1 block wrap-anywhere rounded-lg bg-foreground/10 p-2 text-base">
                {state.secret.password}
              </code>
              <p className="mt-2 text-muted">
                It is shown only now. Pass it on privately; they must change it when they sign in.
              </p>
            </>
          )}
        </div>
      )}

      <Card>
        <h2 className="font-medium">Add a user</h2>
        <form
          action={action}
          className="mt-3 grid gap-3 sm:grid-cols-[1fr_12rem_auto] sm:items-end"
        >
          <input type="hidden" name="intent" value="create" />
          <Field
            label="Username"
            name="username"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            minLength={3}
            maxLength={32}
            pattern="[A-Za-z][A-Za-z0-9._\-]{2,31}"
            title="3 to 32 characters: letters, digits, dot, dash or underscore, starting with a letter"
            required
          />
          <SelectField label="Role" name="role" defaultValue="viewer">
            {roleOptions}
          </SelectField>
          <Button type="submit" variant="solid" disabled={pending}>
            Add user
          </Button>
        </form>
        <p className="mt-3 text-sm text-muted">
          Viewers see market data, signals and backtests without amounts. Admins also see the
          portfolio and use the kill switch. Super admins also manage users.
        </p>
      </Card>

      <ul className="space-y-3">
        {users.map((user) => (
          <li key={user.username}>
            <Card aria-label={user.username} role="group">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-semibold wrap-anywhere">{user.username}</p>
                <p className="text-sm text-muted">
                  {ROLE_LABEL[user.role] ?? user.role} · {user.is_active ? "Active" : "Disabled"}
                  {user.must_change_password ? " · temporary password" : ""}
                </p>
              </div>
              <p className="mt-1 text-sm text-muted">
                {user.last_login_at
                  ? `Last signed in ${user.last_login_at.slice(0, 16).replace("T", " ")} UTC`
                  : "Never signed in"}
              </p>
              {user.username === yourself ? (
                <p className="mt-3 text-sm">This is you.</p>
              ) : (
                <div className="mt-3 flex flex-wrap items-end gap-3">
                  <form action={action} className="flex items-end gap-2">
                    <input type="hidden" name="intent" value="role" />
                    <input type="hidden" name="username" value={user.username} />
                    <SelectField
                      label={`Role of ${user.username}`}
                      name="role"
                      defaultValue={user.role}
                      key={user.role}
                    >
                      {roleOptions}
                    </SelectField>
                    <Button type="submit" disabled={pending}>
                      Save role
                    </Button>
                  </form>
                  <form
                    action={action}
                    onSubmit={
                      user.is_active
                        ? ask(`Disable ${user.username}? They are signed out.`)
                        : undefined
                    }
                  >
                    <input
                      type="hidden"
                      name="intent"
                      value={user.is_active ? "disable" : "enable"}
                    />
                    <input type="hidden" name="username" value={user.username} />
                    <Button type="submit" disabled={pending}>
                      {user.is_active ? "Disable" : "Enable"}
                    </Button>
                  </form>
                  <form
                    action={action}
                    onSubmit={ask(`Reset the password of ${user.username}? They are signed out.`)}
                  >
                    <input type="hidden" name="intent" value="reset" />
                    <input type="hidden" name="username" value={user.username} />
                    <Button type="submit" disabled={pending}>
                      Reset password
                    </Button>
                  </form>
                </div>
              )}
            </Card>
          </li>
        ))}
      </ul>
    </div>
  );
}
