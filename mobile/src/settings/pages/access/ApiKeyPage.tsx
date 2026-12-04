import React, { useState } from "react";
import { Alert } from "react-native";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { autosaveSection, loadFailure, pendingSection } from "../../sections";
import { useSettings } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useAutosave } from "../../useAutosave";
import {
  expiryLabel,
  keyStatus,
  permissionForm,
  permissionsPayload,
  type PermissionForm,
} from "./apiKeys";
import { formatDate, formatRelative } from "../../format";
import { permissionSections } from "./permissionSections";
import { useApiKeys } from "./resources";
import type { Resource } from "../../resources";
import type { ApiKey } from "@opencuria/client/types/credentials";

type Keys = Resource<ApiKey[]>;

function detailsSection(key: ApiKey): NativeFormSection {
  const status = keyStatus(key);
  return {
    id: "details",
    rows: [
      {
        kind: "value",
        id: "prefix",
        label: "Key",
        value: `${key.key_prefix}…`,
        monospace: true,
      },
      {
        kind: "value",
        id: "status",
        label: "Status",
        value: status,
        tone: status === "Active" ? "success" : "danger",
      },
      {
        kind: "value",
        id: "expires",
        label: "Expiry",
        value: expiryLabel(key),
      },
      {
        kind: "value",
        id: "created",
        label: "Created",
        value: formatDate(key.created_at),
      },
      {
        kind: "value",
        id: "last-used",
        label: "Last used",
        value: formatRelative(key.last_used_at, "Never"),
      },
    ],
  };
}

/** Revokes a key after asking; the key list shows it inactive afterwards. */
function useRevoke(key: ApiKey | undefined, keys: Keys) {
  const { client } = useSettings();
  const [revoking, setRevoking] = useState(false);
  const revokeNow = async (target: ApiKey) => {
    setRevoking(true);
    try {
      await client.apiKeys.revoke(target.id);
      keys.set((current) =>
        (current ?? []).map((entry) =>
          entry.id === target.id ? { ...entry, is_active: false } : entry,
        ),
      );
      showToast({
        title: "API key revoked",
        message: "The key can no longer be used.",
        tone: "success",
      });
    } catch (cause) {
      showToast({
        title: "Revocation failed",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setRevoking(false);
    }
  };
  const revoke = () => {
    if (!key) return;
    Alert.alert(
      `Revoke ${key.name}?`,
      `Any integration using ${key.key_prefix}… will immediately lose access. This cannot be undone.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Revoke",
          style: "destructive",
          onPress: () => {
            void revokeNow(key);
          },
        },
      ],
    );
  };
  return { revoking, revoke };
}

/**
 * A key's permissions as edited, saved automatically while it is active:
 * the stored ones until the first change.
 */
function useKeyAccess(key: ApiKey | undefined, keys: Keys) {
  const { client } = useSettings();
  const { permissions } = useApiKeys();
  const [edited, setAccess] = useState<PermissionForm | null>(null);
  const access =
    edited ??
    (key && permissions.data
      ? permissionForm(key.permissions, permissions.data)
      : null);
  const payload = access ? permissionsPayload(access) : null;
  const autosave = useAutosave(
    access,
    async (value) => {
      const body = permissionsPayload(value);
      // `valid` keeps a key without any permission from saving.
      if (!body || !key) return;
      const saved = await client.apiKeys.updatePermissions(key.id, body);
      keys.set((current) =>
        (current ?? []).map((entry) => (entry.id === saved.id ? saved : entry)),
      );
    },
    {
      valid: payload !== null,
      enabled: key?.is_active ?? false,
      failure: "Failed to update permissions",
    },
  );
  return { permissions, access, setAccess, autosave };
}

function revokeSection(revoking: boolean, revoke: () => void) {
  return {
    id: "revoke",
    rows: [
      {
        kind: "button" as const,
        id: "revoke",
        title: "Revoke key",
        symbol: "trash" as const,
        destructive: true,
        busy: revoking,
        disabled: revoking,
        onPress: revoke,
      },
    ],
  };
}

const REVOKED: NativeFormSection = {
  id: "revoked",
  footer: "Revoked keys cannot be used or changed.",
  rows: [],
};

/**
 * One API key: its usage, permissions that save automatically while it is
 * active, and permanent revocation.
 */
export function ApiKeyPage({ keyId }: { keyId: string }): React.JSX.Element {
  const { keys } = useApiKeys();
  const key = keys.data?.find((entry) => entry.id === keyId);
  const { permissions, access, setAccess, autosave } = useKeyAccess(key, keys);
  const { revoking, revoke } = useRevoke(key, keys);

  if (!key)
    return (
      <SettingsPage
        title="API key"
        sections={[]}
        loading={!keys.data && !keys.error}
        empty={
          loadFailure("API key", keys) ?? {
            title: "API key unavailable",
            description: "This key no longer exists.",
            symbol: "exclamationmark.triangle",
          }
        }
        testID="settings-api-key"
      />
    );

  const permissionRows =
    access && permissions.data
      ? [
          ...permissionSections(access, permissions.data, setAccess),
          autosaveSection(autosave),
        ]
      : [
          pendingSection("permissions", {
            loading: "Loading permissions…",
            error: permissions.error,
            retry: () => void permissions.reload(),
          }),
        ];
  const sections: NativeFormSection[] = [
    detailsSection(key),
    // Revoking does not depend on the permissions.
    ...(key.is_active
      ? [...permissionRows, revokeSection(revoking, revoke)]
      : [REVOKED]),
  ];

  return (
    <SettingsPage
      title={key.name}
      sections={sections}
      testID="settings-api-key"
    />
  );
}
