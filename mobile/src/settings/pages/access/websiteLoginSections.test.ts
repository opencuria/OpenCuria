import { describe, expect, it, vi } from "vitest";
import { emptyWebsiteLoginForm } from "@opencuria/chat-core/websiteLogins";
import type { CredentialUsage } from "@opencuria/client/types/credentials";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import {
  usageSection,
  websiteLoginDetailRows,
  websiteLoginRows,
} from "./websiteLoginSections";

const NOW = Date.parse("2026-12-01T12:00:00Z");

type UsageLog = Parameters<typeof usageSection>[0];

function row<Kind extends NativeFormRow["kind"]>(
  rows: NativeFormRow[],
  id: string,
  kind: Kind,
): Extract<NativeFormRow, { kind: Kind }> {
  const found = rows.find((entry) => entry.id === id);
  if (found?.kind !== kind) throw new Error(`No ${kind} row ${id}`);
  return found as Extract<NativeFormRow, { kind: Kind }>;
}

describe("websiteLoginRows", () => {
  it("asks a new login for its user, masked secrets and origins", () => {
    const edit = vi.fn();
    const rows = websiteLoginRows(emptyWebsiteLoginForm(), edit, false);
    expect(rows.map((entry) => entry.id)).toEqual([
      "username",
      "password",
      "totp",
      "origins",
    ]);
    expect(row(rows, "password", "text")).toMatchObject({
      label: "Password",
      secure: true,
    });
    expect(row(rows, "totp", "text")).toMatchObject({
      label: "TOTP seed",
      placeholder: "Optional: base32 secret or otpauth:// link",
      secure: true,
    });
    row(rows, "origins", "text").onChange("https://github.com");
    row(rows, "username", "text").onChange("alice");
    row(rows, "password", "text").onChange("s3cret");
    row(rows, "totp", "text").onChange("JBSWY3DP");
    expect(edit.mock.calls).toEqual([
      [{ origins: "https://github.com" }],
      [{ username: "alice" }],
      [{ password: "s3cret" }],
      [{ totpSeed: "JBSWY3DP" }],
    ]);
  });

  it("keeps stored secrets while editing unless replaced or removed", () => {
    const edit = vi.fn();
    const form = {
      ...emptyWebsiteLoginForm("alice", ["https://github.com"]),
      totpSeed: "typed",
    };
    const rows = websiteLoginRows(form, edit, true);
    expect(row(rows, "password", "text")).toMatchObject({
      label: "New password",
      value: "",
      placeholder: "Leave empty to keep current password",
    });
    expect(row(rows, "origins", "text").value).toBe("https://github.com");
    row(rows, "remove-totp", "toggle").onChange(true);
    expect(edit).toHaveBeenCalledWith({ removeTotp: true, totpSeed: "" });
    const removing = websiteLoginRows(
      { ...form, removeTotp: true },
      edit,
      true,
    );
    expect(row(removing, "totp", "text").disabled).toBe(true);
  });
});

describe("websiteLoginDetailRows", () => {
  it("shows the user name and origins of a website login only", () => {
    const login = buildCredential({
      credential_type: "website_login",
      username: "alice",
      allowed_origins: ["https://github.com", "https://gitlab.com"],
    });
    expect(websiteLoginDetailRows(login)).toEqual([
      expect.objectContaining({ label: "User name", value: "alice" }),
      expect.objectContaining({
        label: "Allowed origins",
        value: "https://github.com\nhttps://gitlab.com",
      }),
    ]);
    expect(
      websiteLoginDetailRows({ ...login, username: "" }).map(
        (entry) => entry.id,
      ),
    ).toEqual(["origins"]);
    expect(websiteLoginDetailRows(buildCredential({}))).toEqual([]);
  });
});

describe("usageSection", () => {
  const use = (overrides: Partial<CredentialUsage>): CredentialUsage => ({
    id: "u1",
    created_at: "2026-12-01T11:55:00Z",
    user_label: "Alice",
    workspace_name: "demo",
    origin: "https://github.com",
    result: "submitted",
    ...overrides,
  });
  const log = (overrides: Partial<UsageLog>): UsageLog => ({
    data: undefined,
    error: null,
    loading: false,
    reload: vi.fn(() => Promise.resolve()),
    ...overrides,
  });

  it("lists each use in plain words, blocked ones as a warning", () => {
    const { title, rows } = usageSection(
      log({
        data: [
          use({}),
          use({
            id: "u2",
            result: "origin_not_allowed",
            origin: "https://evil.example",
            workspace_name: "",
          }),
          use({ id: "u3", result: "no_login_form", origin: "" }),
          use({ id: "u4", result: "filled" }),
        ],
      }),
      NOW,
    );
    expect(title).toBe("Usage");
    expect(rows).toEqual([
      expect.objectContaining({
        title: "https://github.com",
        subtitle: "Filled in and submitted · Alice · demo · 5m ago",
        subtitleTone: "muted",
      }),
      expect.objectContaining({
        title: "https://evil.example",
        subtitle: "Blocked: site not allowed · Alice · 5m ago",
        subtitleTone: "warning",
      }),
      expect.objectContaining({
        title: "Unknown site",
        subtitle: "No login form found · Alice · demo · 5m ago",
      }),
      expect.objectContaining({
        subtitle: "Filled in · Alice · demo · 5m ago",
      }),
    ]);
  });

  it("says it is loading, unused or failed, with Retry", () => {
    expect(usageSection(log({ loading: true }), NOW).rows).toEqual([
      expect.objectContaining({ text: "Loading usage…", busy: true }),
    ]);
    expect(usageSection(log({ data: [] }), NOW).rows).toEqual([
      expect.objectContaining({ text: "Not used yet." }),
    ]);
    const reload = vi.fn(() => Promise.resolve());
    const failed = usageSection(log({ error: "Server down", reload }), NOW);
    expect(failed.rows.map((entry) => entry.id)).toEqual([
      "usage-error",
      "usage-retry",
    ]);
    row(failed.rows, "usage-retry", "button").onPress();
    expect(reload).toHaveBeenCalledTimes(1);
  });
});
