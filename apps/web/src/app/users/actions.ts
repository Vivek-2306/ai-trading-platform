"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { serverApi } from "@/lib/api";
import { logger } from "@/lib/logger";
import { requireAccess } from "@/lib/session";

export type UsersState = {
  error?: string;
  notice?: string;
  /** A temporary password, shown once to the super admin who asked for it. */
  secret?: { username: string; password: string };
};

const ROLES = ["viewer", "admin", "super_admin"] as const;
type Role = (typeof ROLES)[number];

const FAILED = "That did not work. Try again in a moment.";
const text = (form: FormData, name: string): string => {
  const value = form.get(name);
  return typeof value === "string" ? value.trim() : "";
};

type Answer<T> = { data?: T; error?: unknown; response: Response };

function problem(answer: Answer<unknown>): UsersState | null {
  if (answer.response.status === 401) redirect("/login");
  if (answer.data !== undefined) return null;
  const message = (answer.error as { error?: { message?: string } } | undefined)?.error?.message;
  return { error: message ?? FAILED };
}

/** One entry point for the page's forms. It checks access itself, because a server action can
 * be called without opening the page; the API checks again. */
export async function manageUsers(_previous: UsersState, form: FormData): Promise<UsersState> {
  const access = await requireAccess("users:manage");
  if (!access.ok) return { error: "You are not allowed to manage users." };
  const intent = text(form, "intent");
  const username = text(form, "username");
  const role = text(form, "role") as Role;
  if (!username || username.length > 64) return { error: "Enter a username." };
  const init = { cache: "no-store" as const, signal: AbortSignal.timeout(10_000) };
  let result: UsersState;
  try {
    const client = await serverApi();
    if (intent === "create" || intent === "reset") {
      if (intent === "create" && !ROLES.includes(role)) return { error: "Choose a role." };
      const answer =
        intent === "create"
          ? await client.POST("/users", { ...init, body: { username, role } })
          : await client.POST("/users/{username}/reset-password", {
              ...init,
              params: { path: { username } },
            });
      result = problem(answer) ?? {
        notice: intent === "create" ? "User created." : "Password reset.",
        secret: answer.data && {
          username: answer.data.user.username,
          password: answer.data.temporary_password,
        },
      };
    } else if (intent === "role" || intent === "enable" || intent === "disable") {
      if (intent === "role" && !ROLES.includes(role)) return { error: "Choose a role." };
      const answer = await client.PATCH("/users/{username}", {
        ...init,
        params: { path: { username } },
        body: intent === "role" ? { role } : { is_active: intent === "enable" },
      });
      result = problem(answer) ?? { notice: `Saved. ${username} has to sign in again.` };
    } else {
      return { error: FAILED };
    }
  } catch (error) {
    // redirect() works by throwing: let it through.
    if (String((error as { digest?: string }).digest ?? "").startsWith("NEXT_")) throw error;
    // The error only: a response may hold a temporary password.
    logger.warn({ err: String(error) }, "user_change_failed");
    return { error: FAILED };
  }
  revalidatePath("/users");
  return result;
}
