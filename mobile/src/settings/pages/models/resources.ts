/** Server data shared by the provider, account and agent pages. */
import type { ProviderModel } from "@opencuria/chat-core/harnessModels";
import { ApiRequestError } from "@opencuria/client/api";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ProviderConfig } from "@opencuria/client/types/harness";
import { useResource } from "../../resources";
import { useSettings } from "../../SettingsContext";

/** The native catalog; an unavailable catalog is empty, not an error. */
function loadNativeModels(client: OpenCuriaClient): Promise<ProviderModel[]> {
  return client.harness.listEngineModels("native").catch(() => []);
}

/** Claude and Codex catalogs, only counted on the provider rows. */
function loadEngineModels(client: OpenCuriaClient): Promise<ProviderModel[][]> {
  return Promise.all(
    ["claude", "codex"].map((engine) =>
      client.harness.listEngineModels(engine).catch(() => []),
    ),
  );
}

const NO_DEFAULTS: ProviderConfig = {
  small_model: "",
  small_effort: "",
  speech_model: "",
  voice_cleanup_model: "",
};

function isNotFound(error: unknown): boolean {
  return (
    (error instanceof ApiRequestError && error.status === 404) ||
    (error instanceof Error && /not found/i.test(error.message))
  );
}

/** Organization defaults; a server without stored defaults has none. */
async function loadProviderConfig(
  client: OpenCuriaClient,
): Promise<ProviderConfig> {
  try {
    return await client.harness.getDefaultConfig();
  } catch (error) {
    if (isNotFound(error)) return NO_DEFAULTS;
    throw error;
  }
}

/** The native model catalog. */
export function useNativeModels() {
  const { client, resources } = useSettings();
  return useResource(resources, "models:native", () =>
    loadNativeModels(client),
  );
}

/** The Claude and Codex catalogs. */
export function useEngineModels() {
  const { client, resources } = useSettings();
  return useResource(resources, "models:engines", () =>
    loadEngineModels(client),
  );
}

/** Every provider account of the organization and the user. */
export function useProviderAccounts() {
  const { client, resources } = useSettings();
  return useResource(resources, "provider-accounts", () =>
    client.providerAccounts.list(),
  );
}

/** The organization's default models (admins only). */
export function useProviderConfig(enabled: boolean) {
  const { client, resources } = useSettings();
  return useResource(
    resources,
    "provider-config",
    () => loadProviderConfig(client),
    { enabled },
  );
}

/** Speech models for dictation (admins only). */
export function useVoiceSettings(enabled: boolean) {
  const { client, resources } = useSettings();
  return useResource(
    resources,
    "voice-settings",
    () => client.agentSettings.getVoiceSettings(),
    { enabled },
  );
}
