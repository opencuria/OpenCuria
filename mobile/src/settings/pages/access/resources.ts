import type { OpenCuriaClient } from "@opencuria/client/client";
import { useResource } from "../../resources";
import { useSettings } from "../../SettingsContext";

/** Resource keys shared by the access pages. */
export const CREDENTIALS = "credentials";
export const ACTIVE_SERVICES = "credential-services:available";
export const ORGANIZATION_SERVICES = "credential-services:organization";
export const PLUGINS = "plugins";
const API_KEYS = "api-keys";
const API_KEY_PERMISSIONS = "api-key-permissions";

export const loadServices = (client: OpenCuriaClient) =>
  client.credentials.listServices();

/** The signed-in user's API keys and the permissions a key can have. */
export function useApiKeys() {
  const { client, resources } = useSettings();
  const keys = useResource(resources, API_KEYS, () => client.apiKeys.list());
  const permissions = useResource(resources, API_KEY_PERMISSIONS, () =>
    client.apiKeys.permissions(),
  );
  return { keys, permissions };
}
