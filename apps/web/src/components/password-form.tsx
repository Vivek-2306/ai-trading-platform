"use client";

import { useActionState } from "react";
import { changePassword, type FormState } from "@/app/auth-actions";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";

export function PasswordForm({ username }: { username: string }) {
  const [state, action, pending] = useActionState<FormState, FormData>(changePassword, {});
  return (
    <form action={action} className="mt-5 space-y-4">
      {/* Lets password managers save the new password under the right account. */}
      <input type="text" autoComplete="username" value={username} readOnly hidden />
      <Field
        label="Current password"
        name="current_password"
        type="password"
        autoComplete="current-password"
        maxLength={128}
        required
      />
      <Field
        label="New password"
        name="new_password"
        type="password"
        autoComplete="new-password"
        minLength={12}
        maxLength={128}
        hint="At least 12 characters. A few unrelated words work well."
        required
      />
      <Field
        label="New password again"
        name="confirm_password"
        type="password"
        autoComplete="new-password"
        minLength={12}
        maxLength={128}
        required
      />
      {state.error && (
        <p role="alert" className="rounded-xl bg-bad/10 p-3 text-sm text-bad">
          {state.error}
        </p>
      )}
      <Button type="submit" variant="solid" className="w-full" disabled={pending}>
        {pending ? "Saving…" : "Change password"}
      </Button>
    </form>
  );
}
