import { useResource, type ResourceStore } from "../../resources";
import { useSettings } from "../../SettingsContext";

/** Resource keys shared by the access pages. */
export const CREDENTIALS = "credentials";
const ACTIVE_SERVICES = "credential-services:available";
const ORGANIZATION_SERVICES = "credential-services:organization";
const PLUGINS = "plugins";
const API_KEYS = "api-keys";
const API_KEY_PERMISSIONS = "api-key-permissions";

/** The plugins the user can see: integrations, their own, the organization's. */
export function usePlugins() {
  const { client, resources } = useSettings();
  return useResource(resources, PLUGINS, () => client.plugins.list());
}

/** The user's personal and organization credentials. */
export function useCredentials() {
  const { client, resources } = useSettings();
  return useResource(resources, CREDENTIALS, () => client.credentials.list());
}

/** The newest uses of a website login (only loaded for one). */
export function useCredentialUsage(credentialId: string, enabled: boolean) {
  const { client, resources } = useSettings();
  return useResource(
    resources,
    `credential-usage:${credentialId}`,
    () => client.credentials.usage(credentialId),
    { enabled },
  );
}

/** Credential services the user can add credentials for. */
export function useActiveServices() {
  const { client, resources } = useSettings();
  return useResource(resources, ACTIVE_SERVICES, () =>
    client.credentials.listServices(),
  );
}

/** Every credential service of the organization, active or not (admins). */
export function useOrganizationServices() {
  const { client, resources } = useSettings();
  return useResource(resources, ORGANIZATION_SERVICES, () =>
    client.credentialServices.list(),
  );
}

/** After a service changed: the list of active services reloads. */
export function invalidateActiveServices(resources: ResourceStore): void {
  resources.invalidate(ACTIVE_SERVICES);
}

/** The signed-in user's API keys and the permissions a key can have. */
export function useApiKeys() {
  const { client, resources } = useSettings();
  const keys = useResource(resources, API_KEYS, () => client.apiKeys.list());
  const permissions = useResource(resources, API_KEY_PERMISSIONS, () =>
    client.apiKeys.permissions(),
  );
  return { keys, permissions };
}
