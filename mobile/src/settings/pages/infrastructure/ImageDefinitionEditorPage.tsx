import React, { useState } from "react";
import {
  BASE_DISTRO_PRESETS,
  baseDistroLabel,
  envVarsTextValid,
  formBaseDistro,
  imageDefinitionForm,
  imageDefinitionPayload,
  isImageDefinitionFormValid,
  recipeFieldHints,
  type ImageDefinitionForm,
} from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { ImageDefinition } from "@opencuria/client/types/images";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useImageDefinitions } from "./resources";

type Edit = (next: Partial<ImageDefinitionForm>) => void;

function baseDistroRows(
  form: ImageDefinitionForm,
  edit: Edit,
): NativeFormRow[] {
  const preset: NativeFormRow = {
    kind: "picker",
    id: "base-distro",
    label: "Base distro",
    value: form.baseDistroPreset,
    groups: [
      {
        options: [
          ...BASE_DISTRO_PRESETS.map((value) => ({
            value,
            label: baseDistroLabel(value),
          })),
          { value: "custom", label: "Custom…" },
        ],
      },
    ],
    onChange: (baseDistroPreset) => {
      edit({ baseDistroPreset });
    },
  };
  if (form.baseDistroPreset !== "custom") return [preset];
  return [
    preset,
    {
      kind: "text",
      id: "custom-distro",
      label: "Custom base distro",
      placeholder: "e.g. ubuntu:22.04",
      monospace: true,
      value: form.customBaseDistro,
      onChange: (customBaseDistro: string) => {
        edit({ customBaseDistro });
      },
    },
  ];
}

function definitionSection(
  form: ImageDefinitionForm,
  edit: Edit,
  creating: boolean,
): NativeFormSection {
  return {
    id: "definition",
    footer: "QEMU image builds start from Ubuntu cloud images or Windows 11.",
    rows: [
      {
        kind: "text",
        id: "name",
        label: "Name",
        placeholder: "Python Dev Environment",
        value: form.name,
        autoFocus: creating,
        onChange: (name) => {
          edit({ name });
        },
      },
      {
        kind: "text",
        id: "description",
        label: "Description",
        placeholder: "Description",
        value: form.description,
        multiline: true,
        prose: true,
        lines: [2, 4],
        onChange: (description) => {
          edit({ description });
        },
      },
      ...baseDistroRows(form, edit),
    ],
  };
}

/** Packages, baked environment and the init script, hinted for the chosen OS. */
function recipeSections(
  form: ImageDefinitionForm,
  edit: Edit,
): NativeFormSection[] {
  const envValid = envVarsTextValid(form.envVars);
  // Package and script hints follow the selected OS (apt/bash or winget/PowerShell).
  const hints = recipeFieldHints(formBaseDistro(form));
  return [
    {
      id: "packages",
      title: "Packages and environment",
      footer: envValid
        ? `${hints.packagesHint} One KEY=VALUE per line for the environment.`
        : "Each environment line needs a KEY before its “=”.",
      footerTone: envValid ? "muted" : "danger",
      rows: [
        {
          kind: "text",
          id: "packages",
          label: "Pre-installed packages",
          placeholder: hints.packages,
          value: form.packages,
          onChange: (packages) => {
            edit({ packages });
          },
        },
        {
          kind: "text",
          id: "env-vars",
          label: "Baked environment variables",
          placeholder: "NODE_ENV=production",
          multiline: true,
          monospace: true,
          lines: [3, 8],
          value: form.envVars,
          onChange: (envVars) => {
            edit({ envVars });
          },
        },
      ],
    },
    {
      id: "advanced",
      title: "Advanced",
      footer: "The base distro and packages above are applied first.",
      rows: [
        {
          kind: "text",
          id: "init-script",
          label: "Custom init script",
          placeholder: hints.initScript,
          multiline: true,
          monospace: true,
          lines: [4, 14],
          value: form.customInitScript,
          onChange: (customInitScript) => {
            edit({ customInitScript });
          },
        },
      ],
    },
  ];
}

/** Saves a new or edited definition; the definition list shows it. */
function useSaveDefinition(
  definitions: ReturnType<typeof useImageDefinitions>,
) {
  const { client } = useSettings();
  const navigation = useSettingsNavigation();
  const [busy, setBusy] = useState(false);
  const store = async (
    definition: ImageDefinition | null | undefined,
    form: ImageDefinitionForm,
  ) => {
    const payload = imageDefinitionPayload(form);
    if (definition) {
      const saved = await client.images.updateDefinition(
        definition.id,
        payload,
      );
      definitions.set((current) =>
        (current ?? []).map((entry) => (entry.id === saved.id ? saved : entry)),
      );
      navigation.pop();
      return;
    }
    const created = await client.images.createDefinition(payload);
    definitions.set((current) => [...(current ?? []), created]);
    navigation.replace(route("image-definition", created.id));
  };
  const save = async (
    definition: ImageDefinition | null | undefined,
    form: ImageDefinitionForm,
  ) => {
    setBusy(true);
    try {
      await store(definition, form);
      showToast({
        title: definition ? "Definition saved" : "Definition created",
        tone: "success",
      });
    } catch (cause) {
      showToast({
        title: "Could not save the definition",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };
  return { busy, save };
}

/**
 * The definition being edited (`null` while creating) and its form: a new
 * one, or the stored definition's until the first change.
 */
function useDefinitionForm(
  definitionId: string | null,
  definitions: ImageDefinition[] | undefined,
) {
  const definition =
    definitionId === null
      ? null
      : definitions?.find((entry) => entry.id === definitionId);
  const [edited, setForm] = useState<ImageDefinitionForm | null>(null);
  const stored =
    definition === undefined ? null : imageDefinitionForm(definition);
  const form = edited ?? stored;
  const edit: Edit = (next) => {
    if (form) setForm({ ...form, ...next });
  };
  return {
    definition,
    form,
    edit,
    valid: form !== null && isImageDefinitionFormValid(form),
  };
}

const UNAVAILABLE = {
  title: "Definition unavailable",
  description: "This definition no longer exists.",
  symbol: "exclamationmark.triangle",
} as const;

/** Creates or edits an image definition (admins). */
export function ImageDefinitionEditorPage({
  definitionId,
}: {
  /** `null` creates a definition. */
  definitionId: string | null;
}): React.JSX.Element {
  const definitions = useImageDefinitions();
  const { definition, form, edit, valid } = useDefinitionForm(
    definitionId,
    definitions.data,
  );
  const { busy, save } = useSaveDefinition(definitions);
  const sections: NativeFormSection[] = form
    ? [
        definitionSection(form, edit, !definition),
        ...recipeSections(form, edit),
      ]
    : [];

  return (
    <SettingsPage
      title={definition ? "Edit definition" : "New definition"}
      sections={sections}
      loading={!form && !definitions.data && !definitions.error}
      empty={loadFailure("image definition", definitions) ?? UNAVAILABLE}
      primaryAction={{
        title: definition ? "Save" : "Create",
        onPress: () => {
          if (form && valid) void save(definition, form);
        },
        busy,
        disabled: !valid || busy,
        testID: "save-image-definition",
      }}
      testID="settings-image-definition-editor"
    />
  );
}
