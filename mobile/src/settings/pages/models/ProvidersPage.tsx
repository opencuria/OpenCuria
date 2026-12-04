import React, { useState } from "react";
import type { ProviderConfig } from "@opencuria/client/types/harness";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { loadErrorState } from "../../../ui/formStates";
import { refreshError, autosaveSection } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useAutosave, type Autosave } from "../../useAutosave";
import {
  providersSection,
  smallModelSection,
  voiceSection,
  type DefaultsEditing,
  type DefaultsForm,
} from "./providerSections";
import {
  useEngineModels,
  useNativeModels,
  useProviderAccounts,
  useProviderConfig,
  useVoiceSettings,
} from "./resources";

function toForm(config: ProviderConfig): DefaultsForm {
  return {
    small_model: config.small_model,
    small_effort: config.small_effort,
    speech_model: config.speech_model,
    voice_cleanup_model: config.voice_cleanup_model,
  };
}

/**
 * The organization's default models (admins): the stored ones until the
 * first change, saved automatically.
 */
function useDefaults(isAdmin: boolean) {
  const { client } = useSettings();
  const config = useProviderConfig(isAdmin);
  const [edited, setForm] = useState<DefaultsForm | null>(null);
  const form = edited ?? (config.data ? toForm(config.data) : null);
  const autosave = useAutosave(
    form,
    async (value) => {
      const saved = await client.harness.saveDefaultConfig({
        small_model: value.small_model.trim(),
        small_effort: value.small_effort.trim(),
        speech_model: value.speech_model.trim(),
        voice_cleanup_model: value.voice_cleanup_model.trim(),
      });
      config.set(saved);
    },
    { enabled: isAdmin, failure: "Failed to save default models" },
  );
  const edit = (next: Partial<DefaultsForm>) => {
    if (form) setForm({ ...form, ...next });
  };
  return { config, form, edit, autosave };
}

/** The native catalog and every catalog counted on the provider rows. */
function useCatalogs() {
  const native = useNativeModels();
  const engines = useEngineModels();
  const catalog = native.data ?? [];
  return {
    native,
    engines,
    catalog,
    catalogs: [catalog, ...(engines.data ?? [])],
  };
}

/** The default model sections and their save state, once the defaults loaded. */
function adminSections(
  editing: DefaultsEditing | null,
  connected: boolean,
  voice: ReturnType<typeof useVoiceSettings>,
  autosave: Autosave,
): NativeFormSection[] {
  if (!editing) return [];
  return [
    smallModelSection(editing, connected),
    voiceSection(editing, {
      models: voice.data?.models ?? [],
      error: voice.error,
      loading: voice.loading,
      reload: () => void voice.reload(),
    }),
    autosaveSection(autosave),
  ];
}

/** Why the page cannot show anything yet, with Retry; none while loading. */
function providersFailure(
  accounts: { error: string | null; reload: () => Promise<void> },
  config: { error: string | null; reload: () => Promise<void> } | null,
) {
  const error = accounts.error ?? config?.error;
  if (!error) return undefined;
  return loadErrorState("providers", error, () => {
    void accounts.reload();
    if (config) void config.reload();
  });
}

/**
 * Provider & Models: the provider accounts, then (for admins) the
 * organization's small model and dictation models, which save automatically.
 */
export function ProvidersPage(): React.JSX.Element {
  const { isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const accounts = useProviderAccounts();
  const { native, engines, catalog, catalogs } = useCatalogs();
  // Organization-wide defaults are admin settings; members only see accounts.
  const defaults = useDefaults(isAdmin);
  const voice = useVoiceSettings(isAdmin);
  const all = accounts.data ?? [];
  const providers = providersSection(all, catalogs, isAdmin);
  const { form } = defaults;
  const editing: DefaultsEditing | null = form && {
    form,
    edit: defaults.edit,
    catalog,
    choose: navigation.choose,
  };
  const connected = all.some(
    (account) => account.is_active && account.connected,
  );
  const ready = isAdmin ? form !== null : accounts.data !== undefined;
  const visible = ready
    ? [
        providers,
        ...adminSections(editing, connected, voice, defaults.autosave),
      ]
    : [];
  const failure = ready
    ? undefined
    : providersFailure(accounts, isAdmin ? defaults.config : null);
  return (
    <SettingsPage
      title="Provider & Models"
      sections={
        failure ? [] : [...refreshError("accounts", accounts), ...visible]
      }
      empty={failure}
      loading={!ready && !failure}
      onRefresh={async () => {
        await Promise.allSettled([
          accounts.reload(),
          native.reload(),
          engines.reload(),
        ]);
      }}
      testID="settings-providers"
    />
  );
}
