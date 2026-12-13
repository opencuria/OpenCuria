import { describe, expect, it } from "vitest";
import { key, permissions } from "./apiKeys.fixtures";
import {
  accessSummary,
  expiresAt,
  expiryLabel,
  groupPermissions,
  isValidExpiryDate,
  keyStatus,
  keySubtitle,
  localDay,
  permissionForm,
  permissionsPayload,
  setFullAccess,
  togglePermission,
} from "./apiKeys";

const DAY = 86_400_000;
const now = new Date(2026, 11, 7, 10, 0).getTime();
const workspaces = {
  value: "workspaces:read",
  label: "",
  description: "Read workspaces",
  group: "workspaces",
};

describe("groupPermissions", () => {
  it("groups permissions in the order the server lists their groups", () => {
    const groups = groupPermissions([
      ...permissions.slice(0, 1),
      workspaces,
      ...permissions.slice(1),
    ]);
    expect(groups.map((group) => group.group)).toEqual([
      "skills",
      "workspaces",
    ]);
    expect(groups[0]?.permissions.map((entry) => entry.value)).toEqual([
      "skills:read",
      "skills:write",
    ]);
  });
});

describe("accessSummary", () => {
  it("calls a key without or with every permission full access", () => {
    expect(accessSummary([], permissions)).toBe("Full access");
    expect(accessSummary([], undefined)).toBe("Full access");
    expect(accessSummary(["skills:write", "skills:read"], permissions)).toBe(
      "Full access",
    );
  });

  it("counts the permissions of a restricted key", () => {
    expect(accessSummary(["skills:read"], permissions)).toBe("1 permission");
    expect(accessSummary(["skills:read", "skills:write"], undefined)).toBe(
      "2 permissions",
    );
    expect(accessSummary(["skills:read"], [])).toBe("1 permission");
  });
});

describe("key status and expiry", () => {
  it("tells active, expired and revoked keys apart", () => {
    expect(keyStatus(key(), now)).toBe("Active");
    expect(
      keyStatus(key({ expires_at: new Date(now).toISOString() }), now),
    ).toBe("Expired");
    expect(
      keyStatus(key({ expires_at: new Date(now + DAY).toISOString() }), now),
    ).toBe("Active");
    expect(keyStatus(key({ is_active: false }), now)).toBe("Revoked");
  });

  it("labels the expiry date or that the key never expires", () => {
    expect(expiryLabel(key())).toBe("Never expires");
    expect(expiryLabel(key({ expires_at: "2000-01-02T00:00:00Z" }))).toMatch(
      /^Expired .*2000/,
    );
    expect(expiryLabel(key({ expires_at: "2999-01-02T00:00:00Z" }))).toMatch(
      /^Expires .*2999/,
    );
  });

  it("sums a key up for the list", () => {
    expect(
      keySubtitle(key({ permissions: ["skills:read"] }), permissions),
    ).toBe("kai_ab12… · 1 permission · Never expires");
  });
});

describe("expiry choices", () => {
  it("counts preset days from now and ends a custom date with that local day", () => {
    expect(expiresAt("never", "", now)).toBeNull();
    expect(expiresAt("30", "", now)).toBe(
      new Date(now + 30 * DAY).toISOString(),
    );
    expect(expiresAt("custom", "2026-12-24", now)).toBe(
      new Date(2026, 11, 24, 23, 59, 59).toISOString(),
    );
  });

  it("accepts a custom date only from today on", () => {
    expect(localDay(0, now)).toBe("2026-12-07");
    expect(localDay(1, now)).toBe("2026-12-08");
    expect(isValidExpiryDate("2026-12-07", now)).toBe(true);
    expect(isValidExpiryDate("2027-01-01", now)).toBe(true);
    expect(isValidExpiryDate("2026-12-06", now)).toBe(false);
    expect(isValidExpiryDate("2026-12-7", now)).toBe(false);
    expect(isValidExpiryDate("tomorrow", now)).toBe(false);
  });
});

describe("permission form", () => {
  it("opens a key with every permission as full access, else its sorted selection", () => {
    expect(
      permissionForm(["skills:read", "skills:write"], permissions),
    ).toEqual({
      full: true,
      selected: [],
    });
    expect(permissionForm(["skills:write", "a:read"], permissions)).toEqual({
      full: false,
      selected: ["a:read", "skills:write"],
    });
  });

  it("restricts a key starting from every permission and keeps a selection", () => {
    const full = { full: true, selected: [] };
    expect(setFullAccess(full, false, permissions)).toEqual({
      full: false,
      selected: ["skills:read", "skills:write"],
    });
    expect(
      setFullAccess(
        { full: false, selected: ["skills:read"] },
        false,
        permissions,
      ),
    ).toEqual({ full: false, selected: ["skills:read"] });
    expect(
      setFullAccess(
        { full: false, selected: ["skills:read"] },
        true,
        permissions,
      ),
    ).toEqual(full);
  });

  it("toggles permissions but never clears the last one", () => {
    const form = { full: false, selected: ["skills:write"] };
    const both = togglePermission(form, "skills:read", true);
    expect(both.selected).toEqual(["skills:read", "skills:write"]);
    expect(togglePermission(both, "skills:read", true)).toBe(both);
    expect(togglePermission(both, "skills:read", false).selected).toEqual([
      "skills:write",
    ]);
    expect(togglePermission(form, "skills:write", false)).toBe(form);
  });

  it("sends nothing for full access and refuses an empty restriction", () => {
    expect(permissionsPayload({ full: true, selected: ["x"] })).toEqual([]);
    expect(permissionsPayload({ full: false, selected: ["x"] })).toEqual(["x"]);
    expect(permissionsPayload({ full: false, selected: [] })).toBeNull();
  });
});
