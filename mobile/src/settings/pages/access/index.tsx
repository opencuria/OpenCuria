import React from "react";
import { renderFrom, withArgument, withPair } from "../../routes";
import { ApiKeyCreatedPage } from "./ApiKeyCreatedPage";
import { ApiKeyPage } from "./ApiKeyPage";
import { ApiKeysPage } from "./ApiKeysPage";
import { CredentialPage } from "./CredentialPage";
import { CredentialServicesPage } from "./CredentialServicesPage";
import { CredentialsPage } from "./CredentialsPage";
import { NewApiKeyPage } from "./NewApiKeyPage";
import { NewCredentialPage } from "./NewCredentialPage";
import { NewCredentialServicePage } from "./NewCredentialServicePage";
import { PluginEditorPage } from "./PluginEditorPage";
import { PluginMcpImportPage, PluginMcpPage } from "./PluginMcpPages";
import {
  PluginRequirementPage,
  PluginRequirementsPage,
} from "./PluginRequirementPages";
import { PluginSkillPage } from "./PluginSkillPage";
import { PluginPage } from "./PluginPage";
import { PluginSkillViewPage } from "./PluginSkillViewPage";
import { PluginsPage } from "./PluginsPage";
import { PublicKeyPage } from "./PublicKeyPage";

const ACCESS_PAGES = {
  credentials: () => <CredentialsPage />,
  credential: withArgument((id) => <CredentialPage credentialId={id} />),
  "credential-new": (argument: string) => (
    <NewCredentialPage serviceId={argument || undefined} />
  ),
  "credential-public-key": withArgument((id) => (
    <PublicKeyPage credentialId={id} />
  )),
  "credential-services": () => <CredentialServicesPage />,
  "credential-service-new": () => <NewCredentialServicePage />,
  plugins: () => <PluginsPage />,
  plugin: withArgument((id) => <PluginPage pluginId={id} />),
  "plugin-skill-view": withPair((pluginId, skillId) => (
    <PluginSkillViewPage pluginId={pluginId} skillId={skillId} />
  )),
  "plugin-editor": withArgument((key) => <PluginEditorPage draftKey={key} />),
  "plugin-skill": withPair((key, uid) => (
    <PluginSkillPage draftKey={key} uid={uid} />
  )),
  "plugin-mcp": withPair((key, uid) => (
    <PluginMcpPage draftKey={key} uid={uid} />
  )),
  "plugin-mcp-import": withArgument((key) => (
    <PluginMcpImportPage draftKey={key} />
  )),
  "plugin-requirements": withArgument((key) => (
    <PluginRequirementsPage draftKey={key} />
  )),
  "plugin-requirement": withPair((key, uid) => (
    <PluginRequirementPage draftKey={key} uid={uid} />
  )),
  "api-keys": () => <ApiKeysPage />,
  "api-key": withArgument((id) => <ApiKeyPage keyId={id} />),
  "api-key-new": () => <NewApiKeyPage />,
  "api-key-created": withArgument((id) => <ApiKeyCreatedPage keyId={id} />),
};

/**
 * Pages for Credentials, Credential services, Plugins and API keys.
 * Returns `undefined` for routes this group does not own.
 */
export function renderAccessRoute(
  page: string,
  argument: string,
): React.ReactNode {
  return renderFrom(ACCESS_PAGES, page, argument);
}
