/** An MCP server of the plugin being edited, and importing one from JSON. */
import React, { useMemo, useState } from "react";
import {
  emptyVariableRow,
  isSavedSecret,
  looksSecret,
  removeEntry,
  setMcpAuthentication,
  setMcpKind,
  setMcpOAuthRequirement,
  updateEntry,
  type McpKind,
  type McpUrlTransport,
  type PluginMcpForm,
  type SecretSource,
  type VariableRow,
} from "@opencuria/chat-core/pluginForms";
import { parseMcpConfig } from "@opencuria/chat-core/pluginFormImports";
import {
  entryErrors,
  mcpLabel,
} from "@opencuria/chat-core/pluginFormValidation";
import type { Credential } from "@opencuria/client/types/credentials";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePluginDraft } from "./usePluginDraft";
import {
  EACH_WORKSPACE,
  ENTER_VALUE,
  NO_DRAFT,
  REMOVED,
  removeSection,
  useDraftErrors,
  useUsableCredentials,
} from "./pluginEntryParts";
import { useActiveServices } from "./resources";

/**
 * Environment variables (command) or headers (URL), one card each: name,
 * value and whether the value is a secret. Saved secrets keep their value
 * while the field stays empty; a new value is saved as a new credential.
 */
function variableSections(
  mcp: PluginMcpForm,
  credentials: Credential[],
  choose: (row: VariableRow, onSelect: (value: string) => void) => void,
  onChange: (change: (variables: VariableRow[]) => VariableRow[]) => void,
): NativeFormSection[] {
  const command = mcp.kind === "command";
  const title = command ? "Environment variables" : "Headers";
  const noun = command ? "Variable" : "Header";
  const rows = mcp.variables;
  const set = (uid: string, change: (row: VariableRow) => VariableRow) => {
    onChange((current) =>
      current.map((row) => (row.uid === uid ? change(row) : row)),
    );
  };
  const setSource = (uid: string, value: string) => {
    const credential = credentials.find((entry) => entry.id === value);
    const source: SecretSource = credential
      ? "credential"
      : value === EACH_WORKSPACE
        ? "per_user"
        : "value";
    set(uid, (current) =>
      current.source === source && !credential
        ? current
        : {
            ...current,
            source,
            value: "",
            credentialId: credential?.id ?? "",
            credentialName: credential?.name ?? "",
            serviceId: credential?.service_id ?? current.serviceId,
          },
    );
  };
  const sourceLabel = (row: VariableRow) =>
    row.source === "credential"
      ? row.credentialName || "Choose a credential"
      : row.source === "per_user"
        ? "Each workspace adds its own"
        : "Entered value";
  return [
    ...rows.map(
      (row, index): NativeFormSection => ({
        id: `variable-${row.uid}`,
        title: index === 0 ? title : undefined,
        rows: [
          {
            kind: "text",
            id: `variable-key-${row.uid}`,
            label: `${noun} ${String(index + 1)} name`,
            placeholder: "Name",
            monospace: true,
            value: row.key,
            onChange: (key) => {
              set(row.uid, (current) => ({
                ...current,
                key,
                // A name that starts to look secret turns Secret on once.
                secret: current.secret || (!current.key && looksSecret(key)),
              }));
            },
          },
          {
            kind: "toggle",
            id: `variable-secret-${row.uid}`,
            label: "Secret",
            value: row.secret,
            onChange: (secret) => {
              set(row.uid, (current) => ({
                ...current,
                secret,
                value: "",
                source: "value",
                credentialId: "",
                credentialName: "",
                ...(secret ? {} : { serviceId: "", requirementKey: "" }),
              }));
            },
          },
          ...(row.secret
            ? [
                {
                  kind: "value" as const,
                  id: `variable-source-${row.uid}`,
                  label: "Comes from",
                  value: sourceLabel(row),
                  onPress: () => {
                    choose(row, (value) => {
                      setSource(row.uid, value);
                    });
                  },
                },
              ]
            : []),
          ...(!row.secret || row.source === "value"
            ? [
                {
                  kind: "text" as const,
                  id: `variable-value-${row.uid}`,
                  label: `${noun} ${String(index + 1)} value`,
                  placeholder: isSavedSecret(row)
                    ? `Saved · ${row.credentialName}`
                    : "Value",
                  secure: row.secret,
                  monospace: !row.secret,
                  value: row.value,
                  onChange: (value: string) => {
                    set(row.uid, (current) => ({ ...current, value }));
                  },
                },
              ]
            : []),
          {
            kind: "button",
            id: `variable-remove-${row.uid}`,
            title: `Remove ${row.key.trim() || noun.toLowerCase()}`,
            symbol: "minus.circle.fill",
            destructive: true,
            onPress: () => {
              onChange((current) =>
                current.filter((entry) => entry.uid !== row.uid),
              );
            },
          },
        ],
      }),
    ),
    {
      id: "variables",
      title: rows.length ? undefined : title,
      footer:
        "Secret values are kept as credentials of the plugin and never shown again.",
      rows: [
        {
          kind: "button",
          id: "add-variable",
          title: command ? "Add variable" : "Add header",
          symbol: "plus",
          onPress: () => {
            onChange((current) => [...current, emptyVariableRow()]);
          },
        },
      ],
    },
  ];
}

/** Sign-in picker value while no credential is chosen; never a valid key. */
const UNCHOSEN = ":choose";

/**
 * One MCP server of a plugin draft: a command that runs in the workspace,
 * or a URL with optional sign-in, plus its variables or headers.
 */
export function PluginMcpPage({
  draftKey,
  uid,
}: {
  draftKey: string;
  uid: string;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const services = useActiveServices();
  const { draft, update } = usePluginDraft(draftKey);
  const credentials = useUsableCredentials(draft?.form.scope).filter(
    (credential) => credential.credential_type === "env",
  );
  const errors = useDraftErrors(draft?.form);
  const index = draft?.form.mcps.findIndex((entry) => entry.uid === uid) ?? -1;
  const mcp = index >= 0 ? draft!.form.mcps[index] : undefined;
  if (!mcp || !draft)
    return <SettingsPage title="MCP server" sections={[]} empty={REMOVED} />;

  const edit = (next: Partial<PluginMcpForm>) => {
    update((form) =>
      updateEntry(form, "mcps", uid, (entry) => ({ ...entry, ...next })),
    );
  };
  const problems = entryErrors(errors, mcpLabel(mcp, index));
  const oauthRequirements = draft.form.requirements.filter(
    (requirement) =>
      requirement.required &&
      requirement.credentialType === "mcp_oauth" &&
      requirement.reqKey.trim(),
  );
  const signIn =
    mcp.authType === "oauth" ? mcp.oauthRequirementKey || UNCHOSEN : "";
  const signInOptions = [
    { value: "", label: "None" },
    ...oauthRequirements.map((requirement) => ({
      value: requirement.reqKey,
      label:
        services.data?.find((entry) => entry.id === requirement.serviceId)
          ?.name ?? requirement.reqKey,
    })),
  ];
  if (!signInOptions.some((option) => option.value === signIn))
    signInOptions.push({ value: signIn, label: "Choose a credential" });

  const sections: NativeFormSection[] = [
    {
      id: "server",
      footer: problems.join(" ") || undefined,
      footerTone: "danger",
      rows: [
        {
          kind: "text",
          id: "mcp-name",
          label: "Name",
          value: mcp.name,
          autoFocus: !mcp.id && !mcp.name,
          onChange: (name) => {
            edit({ name });
          },
        },
        {
          kind: "segmented",
          id: "mcp-kind",
          label: "Connection",
          value: mcp.kind,
          options: [
            { value: "command", label: "Command" },
            { value: "url", label: "URL" },
          ],
          onChange: (kind) => {
            update((form) => setMcpKind(form, uid, kind as McpKind));
          },
        },
      ],
    },
    mcp.kind === "command"
      ? {
          id: "command",
          footer: "Runs inside the workspace, e.g. npx -y <package>.",
          rows: [
            {
              kind: "text",
              id: "mcp-command",
              label: "Command line",
              monospace: true,
              value: mcp.commandLine,
              onChange: (commandLine) => {
                edit({ commandLine });
              },
            },
          ],
        }
      : {
          id: "endpoint",
          footer:
            mcp.authType === "oauth"
              ? "Each user signs in with their own account. The URL must match the OAuth service."
              : undefined,
          rows: [
            {
              kind: "text",
              id: "mcp-url",
              label: "Server URL",
              keyboard: "url",
              value: mcp.url,
              onChange: (url) => {
                edit({ url });
              },
            },
            {
              kind: "picker",
              id: "mcp-transport",
              label: "Transport",
              value: mcp.transport,
              groups: [
                {
                  options: [
                    { value: "streamable_http", label: "Streamable HTTP" },
                    { value: "sse", label: "SSE" },
                  ],
                },
              ],
              onChange: (transport) => {
                edit({ transport: transport as McpUrlTransport });
              },
            },
            ...(oauthRequirements.length || mcp.authType === "oauth"
              ? [
                  {
                    kind: "picker" as const,
                    id: "mcp-sign-in",
                    label: "Sign-in",
                    value: signIn,
                    groups: [{ options: signInOptions }],
                    onChange: (key: string) => {
                      update((form) => {
                        if (!key)
                          return setMcpAuthentication(form, uid, "none");
                        const next = setMcpAuthentication(form, uid, "oauth");
                        return key === UNCHOSEN
                          ? next
                          : setMcpOAuthRequirement(
                              next,
                              uid,
                              key,
                              services.data ?? [],
                            );
                      });
                    },
                  },
                ]
              : []),
          ],
        },
    ...variableSections(
      mcp,
      credentials,
      (row, onSelect) => {
        navigation.choose({
          title: row.key.trim() || "Secret",
          value:
            row.source === "credential"
              ? row.credentialId
              : row.source === "per_user"
                ? EACH_WORKSPACE
                : ENTER_VALUE,
          groups: [
            {
              options: [
                { value: ENTER_VALUE, label: "Enter a value" },
                { value: EACH_WORKSPACE, label: "Each workspace adds its own" },
              ],
            },
            ...(credentials.length
              ? [
                  {
                    title: "Use a credential",
                    options: credentials.map((credential) => ({
                      value: credential.id,
                      label: credential.name,
                      subtitle: credential.service_name,
                    })),
                  },
                ]
              : []),
          ],
          onSelect,
        });
      },
      (change) => {
        update((form) =>
          updateEntry(form, "mcps", uid, (entry) => ({
            ...entry,
            variables: change(entry.variables),
          })),
        );
      },
    ),
    removeSection("Remove MCP server", () => {
      navigation.pop();
      update((form) => removeEntry(form, "mcps", uid));
    }),
  ];

  return (
    <SettingsPage
      title={mcp.name.trim() || "MCP server"}
      sections={sections}
      testID="settings-plugin-mcp"
    />
  );
}

/**
 * Adds the MCP servers of a pasted configuration: the `mcpServers` JSON of
 * Claude, Cursor or VS Code, a command line or a URL.
 */
export function PluginMcpImportPage({
  draftKey,
}: {
  draftKey: string;
}): React.JSX.Element {
  const navigation = useSettingsNavigation();
  const { draft, update } = usePluginDraft(draftKey);
  const [text, setText] = useState("");
  const parsed = useMemo(
    () => (text.trim() ? parseMcpConfig(text) : null),
    [text],
  );
  if (!draft)
    return (
      <SettingsPage
        title="Paste configuration"
        sections={[]}
        empty={NO_DRAFT}
      />
    );

  const servers = parsed && !parsed.error ? parsed.servers : [];
  const add = () => {
    if (!servers.length) return;
    update((form) => ({ ...form, mcps: [...form.mcps, ...servers] }));
    navigation.pop();
  };
  return (
    <SettingsPage
      title="Paste configuration"
      sections={[
        {
          id: "configuration",
          footer: parsed
            ? (parsed.error ??
              `Adds ${servers.map((server) => server.name || "an MCP server").join(", ")}.`)
            : "Paste mcpServers JSON from a README, a command or a URL.",
          footerTone: parsed?.error ? "danger" : "muted",
          rows: [
            {
              kind: "text",
              id: "mcp-configuration",
              label: "Configuration",
              monospace: true,
              multiline: true,
              lines: [8, 18],
              autoFocus: true,
              value: text,
              onChange: setText,
            },
          ],
        },
      ]}
      primaryAction={{
        title: "Add",
        onPress: add,
        disabled: !servers.length,
        testID: "add-pasted-servers",
      }}
      testID="settings-plugin-mcp-import"
    />
  );
}
