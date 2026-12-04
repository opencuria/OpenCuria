import React, { useState } from "react";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { pendingSection } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import {
  EXPIRY_CHOICES,
  expiresAt,
  isValidExpiryDate,
  localDay,
  permissionsPayload,
  type ExpiryChoice,
  type PermissionForm,
} from "./apiKeys";
import { permissionSections } from "./permissionSections";
import { useApiKeys } from "./resources";
import type { Resource } from "../../resources";
import type { ApiKey } from "@opencuria/client/types/credentials";

/** Resource key of a new key's one-time secret, kept in memory only. */
export const apiKeySecret = (id: string) => `api-key-secret:${id}`;

interface KeyDraft {
  name: string;
  expiry: ExpiryChoice;
  customDate: string;
}

function keySection(
  draft: KeyDraft,
  edit: (next: Partial<KeyDraft>) => void,
  dateValid: boolean,
): NativeFormSection {
  return {
    id: "key",
    footer: dateValid
      ? "Expiry cannot be changed later."
      : "Choose a date from today on.",
    footerTone: dateValid ? "muted" : "danger",
    rows: [
      {
        kind: "text",
        id: "key-name",
        label: "Name",
        placeholder: "e.g. n8n prod",
        value: draft.name,
        autoFocus: true,
        onChange: (name) => {
          edit({ name });
        },
      },
      {
        kind: "picker",
        id: "expiry",
        label: "Expires",
        value: draft.expiry,
        groups: [{ options: [...EXPIRY_CHOICES] }],
        onChange: (value) => {
          edit({ expiry: value as ExpiryChoice });
        },
      },
      ...(draft.expiry === "custom"
        ? [
            {
              kind: "date" as const,
              id: "expiry-date",
              label: "Expiry date",
              mode: "date" as const,
              value: draft.customDate,
              minimumDate: localDay(0),
              onChange: (customDate: string) => {
                edit({ customDate });
              },
            },
          ]
        : []),
    ],
  };
}

/** Creates the key; its secret goes to the next page, kept in memory only. */
function useCreateKey(
  keys: Resource<ApiKey[]>,
): [boolean, (draft: KeyDraft, permissions: string[]) => Promise<void>] {
  const { client, resources } = useSettings();
  const navigation = useSettingsNavigation();
  const [busy, setBusy] = useState(false);
  const create = async (draft: KeyDraft, permissions: string[]) => {
    setBusy(true);
    try {
      const created = await client.apiKeys.create({
        name: draft.name.trim(),
        expires_at: expiresAt(draft.expiry, draft.customDate),
        permissions,
      });
      const { key, ...stored } = created;
      resources.set(apiKeySecret(created.id), key);
      keys.set((current) => [stored, ...(current ?? [])]);
      navigation.replace(route("api-key-created", created.id));
    } catch (cause) {
      showToast({
        title: "Creation failed",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(false);
    }
  };
  return [busy, create];
}

/** Creates an API key; its secret is shown once on the next page. */
export function NewApiKeyPage(): React.JSX.Element {
  const { keys, permissions } = useApiKeys();
  const [draft, setDraft] = useState<KeyDraft>(() => ({
    name: "",
    expiry: "never",
    customDate: localDay(30),
  }));
  const [access, setAccess] = useState<PermissionForm>({
    full: true,
    selected: [],
  });
  const [busy, create] = useCreateKey(keys);
  const payload = permissionsPayload(access);
  const dateValid =
    draft.expiry !== "custom" || isValidExpiryDate(draft.customDate);
  const edit = (next: Partial<KeyDraft>) => {
    setDraft((current) => ({ ...current, ...next }));
  };
  const sections: NativeFormSection[] = [
    keySection(draft, edit, dateValid),
    ...(permissions.data
      ? permissionSections(access, permissions.data, setAccess, {
          footer:
            payload === null ? "Select at least one permission." : undefined,
        })
      : [
          pendingSection("permissions", {
            loading: "Loading permissions…",
            error: permissions.error,
            retry: () => void permissions.reload(),
          }),
        ]),
  ];
  const ready = Boolean(draft.name.trim()) && dateValid && payload !== null;
  return (
    <SettingsPage
      title="New API key"
      sections={sections}
      primaryAction={{
        title: "Create",
        onPress: () => {
          if (ready) void create(draft, payload);
        },
        busy,
        disabled: !ready || busy || (!access.full && !permissions.data),
        testID: "create-api-key",
      }}
      testID="settings-new-api-key"
    />
  );
}
