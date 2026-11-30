"use client";

import { useActionState } from "react";
import { type FormState, login } from "@/app/auth-actions";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";

export function LoginForm({ next }: { next: string }) {
  const [state, action, pending] = useActionState<FormState, FormData>(login, {});
  return (
    <form action={action} className="mt-5 space-y-4">
      <input type="hidden" name="next" value={next} />
      <Field
        label="Username"
        name="username"
        autoComplete="username"
        autoCapitalize="none"
        autoCorrect="off"
        spellCheck={false}
        maxLength={64}
        required
        // Kept after a failed attempt; the password is not.
        defaultValue={state.username}
        key={state.username}
      />
      <Field
        label="Password"
        name="password"
        type="password"
        autoComplete="current-password"
        maxLength={128}
        required
      />
      {state.error && (
        <p role="alert" className="rounded-xl bg-bad/10 p-3 text-sm text-bad">
          {state.error}
        </p>
      )}
      <Button type="submit" variant="solid" className="w-full" disabled={pending}>
        {pending ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}
