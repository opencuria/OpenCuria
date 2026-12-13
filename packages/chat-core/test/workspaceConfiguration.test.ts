import { describe, expect, it } from "vitest";
import {
  autoAttachCredentials,
  evaluateWorkspacePluginSelection,
} from "../src/workspaceConfiguration";
import { itemAt } from "../src/lists";

describe("workspace plugin and credential selection", () => {
  const plugin = {
    id: "plugin-1",
    available: true,
    organization_id: null,
    credential_requirements: [
      { id: "req", key: "GITHUB_TOKEN", required: true, service_id: "github" },
    ],
  };
  const token = {
    id: "token",
    service_id: "github",
    credential_type: "env",
    oauth_connected: false,
  };

  it("blocks saving until required credentials are selected", () => {
    const missing = evaluateWorkspacePluginSelection({
      plugins: [plugin],
      credentials: [token],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: [],
    });
    expect(missing.valid).toBe(false);
    expect(missing.missingRequired).toHaveLength(1);
    const ready = evaluateWorkspacePluginSelection({
      plugins: [plugin],
      credentials: [token],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: ["token"],
    });
    expect(ready.valid).toBe(true);
  });

  it("flags unavailable plugins, removed credentials and duplicate services", () => {
    const result = evaluateWorkspacePluginSelection({
      plugins: [{ ...plugin, organization_id: "other-org" }],
      credentials: [token, { ...token, id: "token-2" }],
      organizationId: "org",
      pluginIds: ["plugin-1"],
      credentialIds: ["token", "token-2", "gone"],
    });
    expect(result.catalog).toHaveLength(0);
    expect(result.unavailablePluginIds).toEqual(["plugin-1"]);
    expect(result.unavailableCredentialIds).toEqual(["gone"]);
    expect(result.duplicateServiceIds).toEqual(["github"]);
    expect(result.valid).toBe(false);
  });

  it("attaches the only matching credential when a plugin is enabled", () => {
    const oauth = {
      id: "oauth",
      service_id: "linear",
      credential_type: "mcp_oauth",
      oauth_connected: false,
    };
    const withOAuth = {
      ...plugin,
      credential_requirements: [
        ...plugin.credential_requirements,
        { id: "req-2", key: "linear", required: true, service_id: "linear" },
      ],
    };
    // Disconnected OAuth credentials are left for the user to reconnect.
    expect(autoAttachCredentials(withOAuth, [], [token, oauth])).toEqual([
      "token",
    ]);
    // Two candidates: the user chooses.
    const ids: string[] = [];
    expect(
      autoAttachCredentials(plugin, ids, [token, { ...token, id: "token-2" }]),
    ).toBe(ids);
    // An existing selection of the service stays.
    expect(
      autoAttachCredentials(
        plugin,
        ["token-2"],
        [token, { ...token, id: "token-2" }],
      ),
    ).toEqual(["token-2"]);
    // A credential the plugin brings itself needs nothing.
    const own = {
      credential_requirements: [
        {
          ...itemAt(plugin.credential_requirements, 0),
          credential_id: "plugin-token",
        },
      ],
    };
    expect(autoAttachCredentials(own, [], [token])).toEqual([]);
  });
});
