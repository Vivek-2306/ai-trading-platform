"use server";

import { createApiClient } from "@aitp/api-client";
import { revalidatePath } from "next/cache";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { clientAddress, isHttps, SESSION_COOKIE, safeNext } from "@/lib/access";
import { env } from "@/lib/env";
import { logger } from "@/lib/logger";
import { apiHeaders } from "@/lib/session";

export type FormState = { error?: string; username?: string };

const UNAVAILABLE = "Sign-in is unavailable right now. Try again in a moment.";

const text = (form: FormData, name: string): string => {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
};

async function authHeaders(): Promise<Record<string, string>> {
  const address = clientAddress(await headers());
  return { ...(await apiHeaders()), ...(address ? { "x-client-ip": address } : {}) };
}

const api = () => createApiClient(env().API_URL);

export async function login(_previous: FormState, form: FormData): Promise<FormState> {
  const username = text(form, "username").trim();
  const password = text(form, "password");
  if (!username || !password || username.length > 64 || password.length > 128) {
    return { error: "Enter your username and password.", username: username.slice(0, 64) };
  }
  let result: { token: string; expires_at: string; mustChange: boolean };
  try {
    const { data, response } = await api().POST("/auth/login", {
      body: { username, password },
      headers: await authHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    if (response.status === 401) return { error: "Wrong username or password.", username };
    if (response.status === 429) {
      const minutes = Math.ceil(Number(response.headers.get("retry-after") ?? "900") / 60);
      return {
        error: `Too many attempts. Wait about ${minutes} minutes before trying again.`,
        username,
      };
    }
    if (!data) return { error: UNAVAILABLE, username };
    result = {
      token: data.token,
      expires_at: data.expires_at,
      mustChange: data.user.must_change_password,
    };
  } catch (error) {
    // The error only: never the form, which holds the password.
    logger.warn({ err: String(error) }, "login_unavailable");
    return { error: UNAVAILABLE, username };
  }
  (await cookies()).set(SESSION_COOKIE, result.token, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps(await headers()),
    path: "/",
    expires: new Date(result.expires_at),
  });
  revalidatePath("/", "layout");
  redirect(result.mustChange ? "/change-password" : safeNext(form.get("next")));
}

export async function logout(): Promise<void> {
  try {
    const { response } = await api().POST("/auth/logout", {
      headers: await apiHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(6000),
    });
    // 401: the session had already ended. Anything else means the server may still hold it.
    if (!response.ok && response.status !== 401) {
      logger.warn({ status: response.status }, "logout_not_confirmed");
    }
  } catch (error) {
    // The browser forgets the session either way; the server drops it when it expires.
    logger.warn({ err: String(error) }, "logout_not_confirmed");
  }
  (await cookies()).delete(SESSION_COOKIE);
  revalidatePath("/", "layout");
  redirect("/login");
}

export async function changePassword(_previous: FormState, form: FormData): Promise<FormState> {
  const current = text(form, "current_password");
  const next = text(form, "new_password");
  if (!current || !next) return { error: "Fill in every field." };
  if (next !== text(form, "confirm_password")) return { error: "The new passwords differ." };
  if (current.length > 128 || next.length > 128) return { error: "Use at most 128 characters." };
  let status: number;
  let message: string | undefined;
  try {
    const { response, error } = await api().POST("/auth/change-password", {
      body: { current_password: current, new_password: next },
      headers: await authHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
    status = response.status;
    message = (error as { error?: { message?: string } } | undefined)?.error?.message;
  } catch (error) {
    logger.warn({ err: String(error) }, "password_change_unavailable");
    return { error: "The password could not be changed right now. Try again." };
  }
  if (status === 401) redirect("/login");
  if (status !== 204) {
    return { error: message ?? "The password could not be changed right now. Try again." };
  }
  revalidatePath("/", "layout");
  redirect("/");
}
