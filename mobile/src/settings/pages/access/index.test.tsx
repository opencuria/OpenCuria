import { routed } from "../../routeElement.fixtures";
import { ApiKeyCreatedPage } from "./ApiKeyCreatedPage";
import { ApiKeyPage } from "./ApiKeyPage";
import { ApiKeysPage } from "./ApiKeysPage";
import { CredentialPage } from "./CredentialPage";
import { CredentialServicesPage } from "./CredentialServicesPage";
import { CredentialsPage } from "./CredentialsPage";
import { renderAccessRoute } from "./index";
import { NewApiKeyPage } from "./NewApiKeyPage";
import { NewCredentialPage } from "./NewCredentialPage";
import { NewCredentialServicePage } from "./NewCredentialServicePage";
import { PluginEditorPage } from "./PluginEditorPage";
import { PluginMcpImportPage, PluginMcpPage } from "./PluginMcpPages";
import { PluginPage } from "./PluginPage";
import {
  PluginRequirementPage,
  PluginRequirementsPage,
} from "./PluginRequirementPages";
import { PluginSkillPage } from "./PluginSkillPage";
import { PluginSkillViewPage } from "./PluginSkillViewPage";
import { PluginsPage } from "./PluginsPage";
import { PublicKeyPage } from "./PublicKeyPage";

describe("renderAccessRoute", () => {
  it.each([
    ["credentials", "", CredentialsPage, {}],
    ["credential", "c1", CredentialPage, { credentialId: "c1" }],
    ["credential-new", "svc", NewCredentialPage, { serviceId: "svc" }],
    ["credential-new", "", NewCredentialPage, { serviceId: undefined }],
    ["credential-public-key", "c1", PublicKeyPage, { credentialId: "c1" }],
    ["credential-services", "", CredentialServicesPage, {}],
    ["credential-service-new", "", NewCredentialServicePage, {}],
    ["plugins", "", PluginsPage, {}],
    ["plugin", "p1", PluginPage, { pluginId: "p1" }],
    [
      "plugin-skill-view",
      "p1:k1",
      PluginSkillViewPage,
      { pluginId: "p1", skillId: "k1" },
    ],
    ["plugin-editor", "draft", PluginEditorPage, { draftKey: "draft" }],
    [
      "plugin-skill",
      "draft:u1",
      PluginSkillPage,
      { draftKey: "draft", uid: "u1" },
    ],
    ["plugin-mcp", "draft:u1", PluginMcpPage, { draftKey: "draft", uid: "u1" }],
    ["plugin-mcp-import", "draft", PluginMcpImportPage, { draftKey: "draft" }],
    [
      "plugin-requirements",
      "draft",
      PluginRequirementsPage,
      { draftKey: "draft" },
    ],
    [
      "plugin-requirement",
      "draft:u1",
      PluginRequirementPage,
      { draftKey: "draft", uid: "u1" },
    ],
    ["api-keys", "", ApiKeysPage, {}],
    ["api-key", "k1", ApiKeyPage, { keyId: "k1" }],
    ["api-key-new", "", NewApiKeyPage, {}],
    ["api-key-created", "k1", ApiKeyCreatedPage, { keyId: "k1" }],
  ])("routes %s %s", (page, argument, type, props) => {
    expect(routed(renderAccessRoute(page, argument))).toEqual({ type, props });
  });

  it("needs the arguments a page names", () => {
    expect(routed(renderAccessRoute("plugin", ""))).toBeNull();
    expect(routed(renderAccessRoute("plugin-skill", "draft"))).toBeNull();
    expect(routed(renderAccessRoute("runners", ""))).toBeNull();
  });
});
