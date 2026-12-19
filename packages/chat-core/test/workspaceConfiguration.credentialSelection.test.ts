import { describe, expect, it } from "vitest";

import {
  evaluateWorkspacePluginSelection,
  toggleWorkspaceCredentialSelection,
} from "../src/workspaceConfiguration";
import { present } from "./testUtils";

describe("workspaceCredentialSelection", () => {
  it("replaces the existing selection for the same service", () => {
    const credentials = [
      { id: "cred-1", service_id: "github" },
      { id: "cred-2", service_id: "github" },
      { id: "cred-3", service_id: "openai" },
    ];

    expect(
      toggleWorkspaceCredentialSelection(
        ["cred-1", "cred-3"],
        present(credentials[1]),
        credentials,
      ),
    ).toEqual(["cred-3", "cred-2"]);
  });

  it("keeps several website logins, which share one service", () => {
    const logins = [
      { id: "github", service_id: "web", credential_type: "website_login" },
      { id: "gitlab", service_id: "web", credential_type: "website_login" },
    ];
    const selected = toggleWorkspaceCredentialSelection(
      ["github"],
      present(logins[1]),
      logins,
    );

    expect(selected).toEqual(["github", "gitlab"]);
    expect(
      evaluateWorkspacePluginSelection({
        plugins: [],
        credentials: logins.map((login) => ({
          ...login,
          oauth_connected: false,
        })),
        organizationId: null,
        pluginIds: [],
        credentialIds: selected,
      }).duplicateServiceIds,
    ).toEqual([]);
  });

  it("removes a credential when it is toggled off", () => {
    const selected = { id: "cred-1", service_id: "github" };

    expect(
      toggleWorkspaceCredentialSelection(["cred-1"], selected, [selected]),
    ).toEqual([]);
  });
});
