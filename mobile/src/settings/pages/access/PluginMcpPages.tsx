/** An MCP server of the plugin being edited, and importing one from JSON. */
import React, { useMemo, useState } from "react";
import {
  removeEntry,
  setMcpAuthentication,
  setMcpKind,
  setMcpOAuthRequirement,
  updateEntry,
  type McpKind,
  type McpUrlTransport,
  type PluginFormModel,
  type PluginMcpForm,
} from "@opencuria/chat-core/pluginForms";
import { parseMcpConfig } from "@opencuria/chat-core/pluginFormImports";
import {
  entryErrors,
  mcpLabel,
} from "@opencuria/chat-core/pluginFormValidation";
import type { CredentialService } from "@opencuria/chat-core/plugins";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePluginDraft } from "./usePluginDraft";
import {
  NO_DRAFT,
  REMOVED,
  findEntry,
  removeSection,
  useDraftErrors,
  useUsableCredentials,
} from "./pluginEntryParts";
import { secretChoice, variableSections } from "./pluginVariables";
import { useActiveServices } from "./resources";

/** Sign-in picker value while no credential is chosen; never a valid key. */
const UNCHOSEN = ":choose";

type DraftUpdate = (change: (form: PluginFormModel) => PluginFormModel) => void;

/** How the MCP server page changes its entry. */
interface McpEditing {
  uid: string;
  update: DraftUpdate;
  edit: (next: Partial<PluginMcpForm>) => void;
}

function serverSection(
  mcp: PluginMcpForm,
  problems: string[],
  { uid, update, edit }: McpEditing,
): NativeFormSection {
  return {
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
  };
}

function commandSection(
  mcp: PluginMcpForm,
  { edit }: McpEditing,
): NativeFormSection {
  return {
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
  };
}

/**
 * Sign-in through a required OAuth credential of the plugin; offered once
 * the plugin has one or the server already signs in.
 */
function signInRows(
  mcp: PluginMcpForm,
  form: PluginFormModel,
  services: CredentialService[],
  { uid, update }: McpEditing,
): NativeFormRow[] {
  const requirements = form.requirements.filter(
    (requirement) =>
      requirement.required &&
      requirement.credentialType === "mcp_oauth" &&
      requirement.reqKey.trim(),
  );
  const oauth = mcp.authType === "oauth";
  if (!requirements.length && !oauth) return [];
  const value = oauth ? mcp.oauthRequirementKey || UNCHOSEN : "";
  const options = [
    { value: "", label: "None" },
    ...requirements.map((requirement) => ({
      value: requirement.reqKey,
      label:
        services.find((entry) => entry.id === requirement.serviceId)?.name ??
        requirement.reqKey,
    })),
  ];
  if (!options.some((option) => option.value === value))
    options.push({ value, label: "Choose a credential" });
  return [
    {
      kind: "picker",
      id: "mcp-sign-in",
      label: "Sign-in",
      value,
      groups: [{ options }],
      onChange: (key: string) => {
        update((current) => {
          if (!key) return setMcpAuthentication(current, uid, "none");
          const next = setMcpAuthentication(current, uid, "oauth");
          return key === UNCHOSEN
            ? next
            : setMcpOAuthRequirement(next, uid, key, services);
        });
      },
    },
  ];
}

function endpointSection(
  mcp: PluginMcpForm,
  { edit }: McpEditing,
  signIn: NativeFormRow[],
): NativeFormSection {
  return {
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
      ...signIn,
    ],
  };
}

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
  const found = findEntry(draft?.form.mcps, uid);
  if (!found || !draft)
    return <SettingsPage title="MCP server" sections={[]} empty={REMOVED} />;

  const { entry: mcp, index } = found;
  const editing: McpEditing = {
    uid,
    update,
    edit: (next) => {
      update((form) =>
        updateEntry(form, "mcps", uid, (entry) => ({ ...entry, ...next })),
      );
    },
  };
  const connection =
    mcp.kind === "command"
      ? commandSection(mcp, editing)
      : endpointSection(
          mcp,
          editing,
          signInRows(mcp, draft.form, services.data ?? [], editing),
        );
  const sections: NativeFormSection[] = [
    serverSection(mcp, entryErrors(errors, mcpLabel(mcp, index)), editing),
    connection,
    ...variableSections(mcp, {
      credentials,
      choose: (row, onSelect) => {
        navigation.choose(secretChoice(row, credentials, onSelect));
      },
      onChange: (change) => {
        update((form) =>
          updateEntry(form, "mcps", uid, (entry) => ({
            ...entry,
            variables: change(entry.variables),
          })),
        );
      },
    }),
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
