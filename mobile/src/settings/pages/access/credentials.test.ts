import { describe, expect, it } from "vitest";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import { emptyWebsiteLoginForm } from "@opencuria/chat-core/websiteLogins";
import { buildCredential } from "@opencuria/client/types/credentials.fixtures";
import {
  acceptsValue,
  canDisconnect,
  canManageCredential,
  canReconnect,
  credentialScopeLabel,
  credentialSubtitle,
  credentialTypeLabel,
  credentialUpdate,
  oauthHandoffUrl,
  oauthStatus,
  serviceUnavailableReason,
} from "./credentials";

const oauth = (overrides: Parameters<typeof buildCredential>[0] = {}) =>
  buildCredential({ credential_type: "mcp_oauth", ...overrides });

describe("credential labels", () => {
  it("name each credential type and scope", () => {
    expect(
      ["env", "file", "ssh_key", "mcp_oauth", "website_login", "other"].map(
        credentialTypeLabel,
      ),
    ).toEqual(["ENV", "File", "SSH key", "OAuth", "Website login", "ENV"]);
    expect(
      credentialScopeLabel(buildCredential({ scope: "organization" })),
    ).toBe("Organization");
    expect(credentialScopeLabel(buildCredential({ scope: "personal" }))).toBe(
      "Personal",
    );
  });

  it("sum a credential up for the list", () => {
    expect(
      credentialSubtitle(
        buildCredential({ service_name: "GitHub", credential_type: "ssh_key" }),
      ),
    ).toBe("GitHub · Personal · SSH key");
  });

  it("sum a website login up by its user and sites, never its secrets", () => {
    const login = buildCredential({
      credential_type: "website_login",
      service_name: "Website Login",
      username: "alice",
      allowed_origins: ["https://github.com", "https://gitlab.com:8443"],
      scope: "organization",
    });
    expect(credentialSubtitle(login)).toBe(
      "alice · github.com, gitlab.com:8443 · Organization",
    );
    expect(credentialSubtitle({ ...login, username: "" })).toBe(
      "github.com, gitlab.com:8443 · Organization",
    );
  });

  it("tell the OAuth connection state", () => {
    expect(oauthStatus(oauth({ oauth_connected: true }))).toEqual({
      label: "Connected",
      tone: "success",
    });
    expect(oauthStatus(oauth({ oauth_reconnect_required: true }))).toEqual({
      label: "Reconnect required",
      tone: "warning",
    });
    expect(oauthStatus(oauth())).toEqual({
      label: "Not connected",
      tone: "warning",
    });
  });
});

describe("canManageCredential", () => {
  it("lets owners manage personal credentials and admins organization ones", () => {
    const personal = buildCredential({ scope: "personal", created_by_id: 7 });
    const shared = buildCredential({ scope: "organization", created_by_id: 7 });
    expect(canManageCredential(personal, 7, false)).toBe(true);
    expect(canManageCredential(personal, 8, true)).toBe(false);
    expect(canManageCredential(shared, 7, false)).toBe(false);
    expect(canManageCredential(shared, 8, true)).toBe(true);
  });
});

describe("OAuth actions", () => {
  it("offer reconnecting a disconnected or expired grant", () => {
    expect(canReconnect(oauth())).toBe(true);
    expect(canReconnect(oauth({ oauth_connected: true }))).toBe(false);
    expect(
      canReconnect(
        oauth({ oauth_connected: true, oauth_reconnect_required: true }),
      ),
    ).toBe(true);
    expect(canReconnect(buildCredential({ credential_type: "env" }))).toBe(
      false,
    );
  });

  it("offer disconnecting a connected or expired grant", () => {
    expect(canDisconnect(oauth({ oauth_connected: true }))).toBe(true);
    expect(canDisconnect(oauth({ oauth_reconnect_required: true }))).toBe(true);
    expect(canDisconnect(oauth())).toBe(false);
    expect(
      canDisconnect(
        buildCredential({ credential_type: "env", oauth_connected: true }),
      ),
    ).toBe(false);
  });

  it("hand a connection over to the webapp with an encoded target", () => {
    expect(
      oauthHandoffUrl("https://curia.example//", { serviceId: "svc 1" }),
    ).toBe(
      "https://curia.example/?settings=credentials&add_credential=svc%201",
    );
    expect(
      oauthHandoffUrl("https://curia.example", { credentialId: "c&1" }),
    ).toBe(
      "https://curia.example/?settings=credentials&reconnect_credential=c%261",
    );
  });
});

describe("credentialUpdate", () => {
  const credential = buildCredential({ name: "Token", credential_type: "env" });

  it("sends a trimmed new name and a new value", () => {
    expect(credentialUpdate(credential, " Work token ", "s3cret")).toEqual({
      name: "Work token",
      value: "s3cret",
    });
    expect(credentialUpdate(credential, "Token ", "s3cret")).toEqual({
      value: "s3cret",
    });
  });

  it("sends nothing without a change or with an empty name", () => {
    expect(credentialUpdate(credential, "Token", "")).toBeNull();
    expect(credentialUpdate(credential, "  ", "s3cret")).toBeNull();
  });

  it("takes a value only for environment and file credentials", () => {
    expect(["env", "file", "ssh_key", "mcp_oauth"].map(acceptsValue)).toEqual([
      true,
      true,
      false,
      false,
    ]);
    expect(
      credentialUpdate(
        buildCredential({ name: "Key", credential_type: "ssh_key" }),
        "Key",
        "ignored",
      ),
    ).toBeNull();
  });
});

describe("credentialUpdate of a website login", () => {
  const login = buildCredential({
    name: "GitHub",
    credential_type: "website_login",
    username: "alice",
    allowed_origins: ["https://github.com"],
  });
  const stored = emptyWebsiteLoginForm("alice", ["https://github.com"]);

  it("sends nothing while the stored login is unchanged", () => {
    expect(credentialUpdate(login, "GitHub", "", stored)).toBeNull();
    expect(
      credentialUpdate(login, "Work GitHub", "", {
        ...stored,
        origins: " https://github.com \n",
      }),
    ).toEqual({ name: "Work GitHub" });
  });

  it("sends the changed login; blank secrets keep the stored ones", () => {
    expect(
      credentialUpdate(login, "GitHub", "", {
        ...stored,
        username: " bob ",
        origins: "https://github.com\nhttps://gist.github.com",
      }),
    ).toEqual({
      website_login: {
        username: "bob",
        allowed_origins: ["https://github.com", "https://gist.github.com"],
      },
    });
    expect(
      credentialUpdate(login, "GitHub", "", { ...stored, password: "s3cret" }),
    ).toEqual({
      website_login: {
        username: "alice",
        allowed_origins: ["https://github.com"],
        password: "s3cret",
      },
    });
    expect(
      credentialUpdate(login, "GitHub", "", { ...stored, removeTotp: true }),
    ).toMatchObject({ website_login: { totp_seed: "" } });
  });

  it("refuses a login without origins", () => {
    expect(
      credentialUpdate(login, "GitHub", "", {
        ...stored,
        password: "s3cret",
        origins: " ",
      }),
    ).toBeNull();
  });
});

describe("serviceUnavailableReason", () => {
  const service: CredentialService = {
    id: "svc",
    name: "GitHub",
    slug: "github",
    description: "",
    credential_type: "env",
    organization_id: null,
    env_var_name: "GITHUB_TOKEN",
    target_path: "",
    label: "",
    oauth_server_url: "",
    is_active: true,
  };

  it("explains a missing or inactive service and accepts an active one", () => {
    expect(serviceUnavailableReason(undefined)).toMatch(/unavailable/);
    expect(serviceUnavailableReason({ ...service, is_active: false })).toBe(
      "GitHub is inactive for this organization. Ask an admin to activate it before creating credentials.",
    );
    expect(serviceUnavailableReason(service)).toBeNull();
  });
});
