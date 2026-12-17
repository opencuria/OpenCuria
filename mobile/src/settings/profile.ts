import type { AuthUser, Organization } from "@opencuria/client/types/account";

/** The name shown for the signed-in user: full name, else the email address. */
export function profileName(
  user: Pick<AuthUser, "first_name" | "last_name" | "email">,
): string {
  const name = [user.first_name, user.last_name]
    .map((part) => part.trim())
    .filter(Boolean)
    .join(" ");
  return name || user.email || "Account";
}

/** Up to two initials, e.g. "AL" for Ada Lovelace or "A" for ada@example.com. */
export function profileInitials(
  user: Pick<AuthUser, "first_name" | "last_name" | "email">,
): string {
  const first = user.first_name.trim();
  const last = user.last_name.trim();
  if (first || last) return `${first.charAt(0)}${last.charAt(0)}`.toUpperCase();
  const local = user.email.split("@")[0] ?? "";
  const [head, next] = local.split(/[._-]+/).filter(Boolean);
  const letters =
    head && next
      ? `${head.charAt(0)}${next.charAt(0)}`
      : local.charAt(0) || "?";
  return letters.toUpperCase();
}

/**
 * Instance admins manage the runners every organization shares; servers
 * before instance runners omit the flag.
 */
export function isInstanceAdmin(
  user: Partial<Pick<AuthUser, "is_instance_admin">>,
): boolean {
  return user.is_instance_admin ?? false;
}

/**
 * Accounts with a local password can change it; single sign-on accounts may
 * have none. A profile saved by an older app version lacks the flag.
 */
export function canChangePassword(
  user: Partial<Pick<AuthUser, "has_password">>,
): boolean {
  return user.has_password ?? true;
}

/** Org admins manage shared settings, runners and credential services. */
export function isOrganizationAdmin(
  organizations: Organization[],
  organizationId: string | null | undefined,
): boolean {
  return (
    organizations.find((organization) => organization.id === organizationId)
      ?.role === "admin"
  );
}
