/** For tests about something other than sign-in: a super admin is signed in. Sign-in itself
 * is covered by the auth tests. */
import type { Me } from "@/lib/access";

export const SUPER_ADMIN: Me = {
  username: "boss",
  role: "super_admin",
  permissions: ["market:read", "portfolio:read", "risk:operate", "users:manage"],
  must_change_password: false,
};
export const VIEWER: Me = {
  username: "watcher",
  role: "viewer",
  permissions: ["market:read"],
  must_change_password: false,
};

export const sessionToken = async () => null;
export const apiHeaders = async () => ({});
export const getSession = async () => ({ state: "signed_in", user: SUPER_ADMIN });
export const requireAccess = async () => ({ ok: true, user: SUPER_ADMIN });
