import React, { useState } from "react";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Credential } from "@opencuria/client/types/credentials";
import {
  emptyWebsiteLoginForm,
  type WebsiteLoginForm,
} from "@opencuria/chat-core/websiteLogins";
import { Alert, Linking } from "react-native";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import type { NativeSymbol } from "../../../ui/controls.types";
import { route } from "../../routes";
import { MissingItemPage } from "../../MissingItemPage";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { useForegroundReload } from "../../useForegroundReload";
import {
  acceptsValue,
  canDisconnect,
  canManageCredential,
  canReconnect,
  credentialScopeLabel,
  credentialTypeLabel,
  credentialUpdate,
  oauthHandoffUrl,
  oauthStatus,
} from "./credentials";
import { formatDate } from "../../format";
import { useCredentialUsage, useCredentials } from "./resources";
import {
  usageSection,
  websiteLoginDetailRows,
  websiteLoginRows,
} from "./websiteLoginSections";
import { showFailure, showSuccess } from "../../feedback";

export const BROWSER_HANDOFF_NOTE =
  "Finish connecting in your browser. You need to be signed in to OpenCuria there; this list updates when you return.";

/** A credential action: its id while busy, the toasts and whether to leave. */
interface CredentialAction {
  id: string;
  action: () => Promise<void>;
  success: string;
  failure: string;
  leave?: boolean;
}

/** Runs one credential action at a time and reloads the list afterwards. */
function useCredentialActions(reload: () => Promise<void>) {
  const navigation = useSettingsNavigation();
  const [busy, setBusy] = useState<string | null>(null);
  const run = async ({
    id,
    action,
    success,
    failure,
    leave,
  }: CredentialAction) => {
    setBusy(id);
    try {
      await action();
      await reload();
      showSuccess(success);
      if (leave) navigation.pop();
    } catch (cause) {
      showFailure(failure, cause);
    } finally {
      setBusy(null);
    }
  };
  /** Asks before running a destructive action. */
  const confirmed = (
    prompt: { title: string; message: string; button: string },
    action: CredentialAction,
  ) => {
    Alert.alert(prompt.title, prompt.message, [
      { text: "Cancel", style: "cancel" },
      {
        text: prompt.button,
        style: "destructive",
        onPress: () => {
          void run(action);
        },
      },
    ]);
  };
  return { busy, run, confirmed };
}

type CredentialActions = ReturnType<typeof useCredentialActions>;

function monospaceValue(
  id: string,
  label: string,
  value: string | null,
): NativeFormRow[] {
  return value ? [{ kind: "value", id, label, value, monospace: true }] : [];
}

function detailRows(credential: Credential): NativeFormRow[] {
  const status = oauthStatus(credential);
  return [
    {
      kind: "value",
      id: "service",
      label: "Service",
      value: credential.service_name,
    },
    {
      kind: "value",
      id: "type",
      label: "Type",
      value: `${credentialTypeLabel(credential.credential_type)} · ${credentialScopeLabel(credential)}`,
    },
    ...websiteLoginDetailRows(credential),
    ...monospaceValue("env", "Environment variable", credential.env_var_name),
    ...monospaceValue("path", "Target path", credential.target_path),
    ...(credential.credential_type === "mcp_oauth"
      ? [
          {
            kind: "value" as const,
            id: "oauth",
            label: "Connection",
            value: status.label,
            tone: status.tone,
          },
        ]
      : []),
    {
      kind: "value",
      id: "created",
      label: "Created",
      value: formatDate(credential.created_at),
    },
  ];
}

/** The field replacing a stored value: a file's contents or a secret. */
function valueRow(
  credential: Credential,
  value: string,
  setValue: (value: string) => void,
): NativeFormRow | null {
  if (!acceptsValue(credential.credential_type)) return null;
  const common = {
    kind: "text",
    id: "value",
    label: "New value",
    value,
    onChange: setValue,
  } as const;
  return credential.credential_type === "file"
    ? {
        ...common,
        placeholder: "Leave empty to keep current file contents",
        multiline: true,
        monospace: true,
        lines: [4, 10],
      }
    : {
        ...common,
        placeholder: "Leave empty to keep current value",
        secure: true,
      };
}

/**
 * An edit of a credential: the stored name, an empty value and the stored
 * website login until the user changes them.
 */
function useCredentialEdit(credential: Credential | undefined) {
  const [name, setName] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [login, setLogin] = useState<Partial<WebsiteLoginForm>>({});
  return {
    name: name ?? credential?.name ?? "",
    setName,
    value,
    setValue,
    login: {
      ...emptyWebsiteLoginForm(
        credential?.username,
        credential?.allowed_origins,
      ),
      ...login,
    },
    editLogin: (next: Partial<WebsiteLoginForm>) => {
      setLogin((current) => ({ ...current, ...next }));
    },
    reset: () => {
      setName(null);
      setValue("");
      setLogin({});
    },
  };
}

/** What the edit section shows and changes. */
type CredentialEdit = ReturnType<typeof useCredentialEdit>;

function editSection(
  credential: Credential,
  edit: CredentialEdit,
): NativeFormSection {
  const replace = valueRow(credential, edit.value, edit.setValue);
  return {
    id: "edit",
    title: "Edit",
    footer: replace
      ? "Only fill in a new value to replace the stored one."
      : undefined,
    rows: [
      {
        kind: "text",
        id: "name",
        label: "Name",
        placeholder: "Credential name",
        value: edit.name,
        onChange: edit.setName,
      },
      ...(replace ? [replace] : []),
      ...(credential.credential_type === "website_login"
        ? websiteLoginRows(edit.login, edit.editLogin, true)
        : []),
    ],
  };
}

function linkSection(
  credential: Credential,
  manageable: boolean,
  serverUrl: string,
): NativeFormSection {
  const reconnect = manageable && canReconnect(credential);
  return {
    id: "actions",
    footer:
      reconnect && credential.credential_type === "mcp_oauth"
        ? BROWSER_HANDOFF_NOTE
        : undefined,
    rows: [
      ...(credential.has_public_key
        ? [
            {
              kind: "link" as const,
              id: "public-key",
              title: "Public key",
              symbol: "key" as const,
              route: route("credential-public-key", credential.id),
            },
          ]
        : []),
      ...(reconnect
        ? [
            {
              kind: "button" as const,
              id: "reconnect",
              title: "Reconnect in browser",
              symbol: "arrow.up.right.square" as const,
              onPress: () =>
                void Linking.openURL(
                  oauthHandoffUrl(serverUrl, { credentialId: credential.id }),
                ),
            },
          ]
        : []),
    ],
  };
}

/** Disconnecting and deleting, for those who manage the credential. */
function dangerRows(
  credential: Credential,
  client: OpenCuriaClient,
  { busy, confirmed }: CredentialActions,
): NativeFormRow[] {
  const button = (id: string, title: string, symbol: NativeSymbol) => ({
    kind: "button" as const,
    id,
    title,
    symbol,
    destructive: true,
    busy: busy === id,
    disabled: Boolean(busy),
  });
  const disconnect = {
    ...button("disconnect", "Disconnect", "powerplug"),
    onPress: () => {
      confirmed(
        {
          title: `Disconnect ${credential.name}?`,
          message:
            "This removes the provider connection. Workspace associations are preserved.",
          button: "Disconnect",
        },
        {
          id: "disconnect",
          action: () => client.credentials.disconnectOAuth(credential.id),
          success: "OAuth disconnected",
          failure: "Disconnect failed",
        },
      );
    },
  };
  const remove = {
    ...button("delete", "Delete credential", "trash"),
    onPress: () => {
      confirmed(
        {
          title: `Delete ${credential.name}?`,
          message:
            "Deletion may be blocked while a workspace or required plugin depends on this credential.",
          button: "Delete",
        },
        {
          id: "delete",
          action: () => client.credentials.delete(credential.id),
          success: "Credential deleted",
          failure: "Deletion failed",
          leave: true,
        },
      );
    },
  };
  return canDisconnect(credential) ? [disconnect, remove] : [remove];
}

const CREDENTIAL_PAGE = { testID: "settings-credential" } as const;

/**
 * One credential: its service and target, renaming or replacing its value
 * (a website login: its user name, secrets and origins, and its usage) for
 * those who manage it, OAuth reconnection in the browser, and deletion.
 */
export function CredentialPage({
  credentialId,
}: {
  credentialId: string;
}): React.JSX.Element {
  const { client, user, isAdmin, serverUrl } = useSettings();
  const credentials = useCredentials();
  useForegroundReload(credentials.reload);
  const actions = useCredentialActions(credentials.reload);
  const credential = credentials.data?.find(
    (entry) => entry.id === credentialId,
  );
  const websiteLogin = credential?.credential_type === "website_login";
  const usage = useCredentialUsage(credentialId, websiteLogin);
  const edit = useCredentialEdit(credential);

  if (!credential)
    return (
      <MissingItemPage
        {...CREDENTIAL_PAGE}
        title="Credential"
        things="credential"
        resource={credentials}
        unavailable={{
          title: "Credential unavailable",
          description: "This credential no longer exists.",
        }}
      />
    );

  const manageable = canManageCredential(credential, user.id, isAdmin);
  const update = credentialUpdate(
    credential,
    edit.name,
    edit.value,
    websiteLogin ? edit.login : undefined,
  );
  const save = () => {
    if (!update) return;
    void actions.run({
      id: "save",
      action: async () => {
        await client.credentials.update(credential.id, update);
        edit.reset();
      },
      success: "Credential updated",
      failure: "Update failed",
    });
  };
  const sections: NativeFormSection[] = [
    { id: "details", rows: detailRows(credential) },
    ...(manageable ? [editSection(credential, edit)] : []),
    ...(websiteLogin ? [usageSection(usage)] : []),
    linkSection(credential, manageable, serverUrl),
    // Destructive actions stand alone, last.
    {
      id: "danger",
      rows: manageable ? dangerRows(credential, client, actions) : [],
    },
  ].filter((section) => section.rows.length || section.footer);

  return (
    <SettingsPage
      {...CREDENTIAL_PAGE}
      title={credential.name}
      sections={sections}
      primaryAction={
        manageable
          ? {
              title: "Save",
              onPress: save,
              busy: actions.busy === "save",
              disabled: !update || Boolean(actions.busy),
              testID: "save-credential",
            }
          : undefined
      }
    />
  );
}
