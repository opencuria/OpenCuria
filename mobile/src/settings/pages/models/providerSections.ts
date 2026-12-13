/** Sections of the Provider & Models page: accounts, small model, voice. */
import {
  resolveCatalogModel,
  snapEffort,
  type ProviderModel,
} from "@opencuria/chat-core/harnessModels";
import {
  PROVIDER_ACCOUNT_PROVIDERS,
  providerAccountsSummary,
  providerModelCount,
  type ProviderAccount,
} from "@opencuria/chat-core/providerAccounts";
import type { ProviderConfig } from "@opencuria/client/types/harness";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { errorRows } from "../../../ui/formStates";
import { route } from "../../routes";
import type { SettingsChoice } from "../../SettingsContext";
import { effortGroups, modelChoice, modelLabel } from "./catalog";

/** The organization's default models as edited. */
export type DefaultsForm = ProviderConfig;

/** How the default model rows change the form. */
export interface DefaultsEditing {
  form: DefaultsForm;
  edit: (next: Partial<DefaultsForm>) => void;
  catalog: ProviderModel[];
  choose: (choice: SettingsChoice) => void;
}

/** A model: picked from `options`, or typed when there is no catalog. */
function modelRow(
  row: {
    id: string;
    label: string;
    value: string;
    none: string;
    onSelect: (model: string) => void;
    options: ProviderModel[];
  },
  choose: (choice: SettingsChoice) => void,
): NativeFormRow {
  const { id, label, value, none, onSelect, options } = row;
  if (!options.length)
    return {
      kind: "text",
      id,
      label,
      placeholder: `${label} (provider/model-id)`,
      value,
      onChange: onSelect,
    };
  return {
    kind: "value",
    id,
    label,
    value: modelLabel(options, value, none),
    onPress: () => {
      choose(
        modelChoice({ title: label, models: options, value, onSelect, none }),
      );
    },
  };
}

/** Each provider: its accounts and how many catalog models it offers. */
export function providersSection(
  accounts: ProviderAccount[],
  catalogs: ProviderModel[][],
  isAdmin: boolean,
): NativeFormSection {
  return {
    id: "providers",
    title: "Providers",
    footer: isAdmin
      ? "Manage personal and organization-shared accounts. Provider secrets are encrypted at rest."
      : "Connect personal accounts or use organization-shared ones. Provider secrets are encrypted at rest.",
    rows: PROVIDER_ACCOUNT_PROVIDERS.map((provider): NativeFormRow => {
      const own = accounts.filter(
        (account) => account.provider === provider.id,
      );
      const models = providerModelCount(provider, catalogs);
      return {
        kind: "link",
        id: `provider-${provider.id}`,
        testID: `provider-${provider.id}`,
        title: provider.name,
        subtitle: providerAccountsSummary(provider, own),
        subtitleTone: own.some((account) => account.is_active)
          ? "success"
          : "muted",
        value: models ? `${String(models)} models` : undefined,
        route: route("provider", provider.id),
      };
    }),
  };
}

/** An uncatalogued id keeps the effort; no model has none. */
function smallEffort(
  catalog: ProviderModel[],
  id: string,
  effort: string,
): string {
  if (!id) return "";
  const model = resolveCatalogModel(catalog, id);
  return model ? snapEffort(model, effort) : effort;
}

/** The small model for background tasks and its effort. */
export function smallModelSection(
  editing: DefaultsEditing,
  connected: boolean,
): NativeFormSection {
  const { form, edit, catalog } = editing;
  const small = resolveCatalogModel(catalog, form.small_model);
  const note: NativeFormRow[] = connected
    ? []
    : [
        {
          kind: "note",
          id: "no-provider",
          text: "No provider connected yet. Connect an account above to browse available models.",
          tone: "warning",
        },
      ];
  const effort: NativeFormRow[] = small?.reasoning_efforts.length
    ? [
        {
          kind: "picker",
          id: "small-effort",
          label: "Effort",
          value: form.small_effort,
          groups: effortGroups(small),
          onChange: (value: string) => {
            edit({ small_effort: value });
          },
        },
      ]
    : [];
  return {
    id: "small-model",
    title: "Small model",
    footer:
      "Background tasks like session titles and compaction. Primary and subagent models are configured under Agents.",
    rows: [
      ...note,
      modelRow(
        {
          id: "small-model",
          label: "Model",
          value: form.small_model,
          none: "None",
          options: catalog,
          onSelect: (id) => {
            edit({
              small_model: id,
              small_effort: smallEffort(catalog, id, form.small_effort),
            });
          },
        },
        editing.choose,
      ),
      ...effort,
    ],
  };
}

/** Speech models offered by the server, as catalog entries. */
function speechCatalog(
  models: { id: string; name: string }[],
): ProviderModel[] {
  return models.map((model) => ({
    ...model,
    provider: model.id.split("/")[0] ?? "",
    reasoning_efforts: [],
    default_effort: "",
    supports_tools: false,
    context_length: 0,
    max_output_tokens: 0,
  }));
}

/** The speech list's state; a failed load still lets the user type a model. */
export interface SpeechModels {
  models: { id: string; name: string }[];
  error: string | null;
  loading: boolean;
  reload: () => void;
}

/** Dictation: speech recognition and text cleanup models. */
export function voiceSection(
  editing: DefaultsEditing,
  speech: SpeechModels,
): NativeFormSection {
  const { form, edit, catalog, choose } = editing;
  return {
    id: "voice",
    title: "Voice input",
    footer:
      "Models used for dictation. Audio is sent to your selected speech provider.",
    rows: [
      ...(speech.error
        ? errorRows(
            "speech-models",
            "Couldn’t load speech models. You can enter a model ID manually.",
            speech.reload,
            speech.loading,
          )
        : []),
      modelRow(
        {
          id: "speech-model",
          label: "Speech recognition",
          value: form.speech_model,
          none: "Automatic",
          options: speechCatalog(speech.models),
          onSelect: (model) => {
            edit({ speech_model: model });
          },
        },
        choose,
      ),
      modelRow(
        {
          id: "cleanup-model",
          label: "Text cleanup",
          value: form.voice_cleanup_model,
          none: "Small model / Build default",
          options: catalog,
          onSelect: (model) => {
            edit({ voice_cleanup_model: model });
          },
        },
        choose,
      ),
    ],
  };
}
