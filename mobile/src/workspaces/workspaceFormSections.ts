/**
 * Form sections shared by "New workspace" and the workspace detail screen:
 * plugins with their credential requirements, credentials, and resources.
 */
import {
  evaluateWorkspacePluginSelection,
  type WorkspacePluginSelection,
  autoAttachCredentials,
  isCredentialConnected,
  pluginsUsingCredential,
  toggleWorkspaceCredentialSelection,
  workspaceSelectionSummary,
  type WorkspaceSelectionSummary,
} from "@opencuria/chat-core/workspaceConfiguration";
import {
  areQemuResourcesValid,
  type QemuResourceLimits,
  type QemuResources,
} from "@opencuria/chat-core/workspaceCreation";
import type { Credential } from "@opencuria/client/types/credentials";
import type { Plugin } from "@opencuria/chat-core/plugins";
import { errorRows } from "../ui/formStates";
import type { NativeFormRow, NativeFormSection } from "../ui/NativeForm.types";
import type { WorkspaceCatalog } from "./useWorkspaceCatalog";
import {
  diskStep,
  formatDisk,
  formatMemory,
  formatVcpus,
  memoryStep,
} from "./workspacePresentation";

const DESKTOP_PRESETS: [number, number][] = [
  [1280, 800],
  [1440, 900],
  [1920, 1080],
  [2560, 1440],
  [3840, 2160],
];

function pluginSubtitle(
  plugin: Plugin,
  selected: boolean,
  credentials: Credential[],
  selectedCredentials: Credential[],
): { text?: string | undefined; tone?: "muted" | "warning" } {
  // Credentials the plugin brings itself need nothing from the workspace.
  const required = plugin.credential_requirements.filter(
    (requirement) => requirement.required && !requirement.credential_id,
  );
  if (!selected || !required.length)
    return { text: plugin.description || undefined };
  const missing = required.filter(
    (requirement) =>
      !selectedCredentials.some(
        (credential) =>
          credential.service_id === requirement.service_id &&
          isCredentialConnected(credential),
      ),
  );
  if (!missing.length)
    return {
      text: `Uses ${required.map((requirement) => requirement.service_name).join(", ")}`,
    };
  const available = missing.filter((requirement) =>
    credentials.some(
      (credential) =>
        credential.service_id === requirement.service_id &&
        isCredentialConnected(credential),
    ),
  );
  const names = missing
    .map((requirement) => requirement.service_name)
    .join(", ");
  return {
    text:
      available.length === missing.length
        ? `Choose a credential for ${names}`
        : `Add a credential for ${names} in Settings → Credentials`,
    tone: "warning",
  };
}

const CHOOSE = "";
const NONE = "__none__";

/**
 * Rows below an enabled plugin, one per credential it takes from the
 * workspace: a picker of the matching credentials, or how to get one.
 */
function requirementRows(
  plugin: Plugin,
  { catalog, credentialIds, onCredentialIds, disabled }: SelectionContext,
): NativeFormRow[] {
  const credentials = catalog.credentials;
  return plugin.credential_requirements
    .filter((requirement) => !requirement.credential_id)
    .flatMap((requirement): NativeFormRow[] => {
      const ofService = credentials.filter(
        (credential) => credential.service_id === requirement.service_id,
      );
      const choices = ofService.filter(isCredentialConnected);
      const id = `requirement-${plugin.id}-${requirement.id}`;
      const label = requirement.required
        ? requirement.service_name
        : `${requirement.service_name} (optional)`;
      if (!choices.length) {
        if (!requirement.required) return [];
        const disconnected = ofService[0];
        return [
          {
            kind: "note",
            id,
            symbol: "key.horizontal",
            tone: "warning",
            text: disconnected
              ? `Reconnect ${disconnected.name} in the web app`
              : `Add a credential for ${requirement.service_name} in Settings → Credentials`,
          },
        ];
      }
      const attached = choices.find((credential) =>
        credentialIds.includes(credential.id),
      );
      return [
        {
          kind: "picker",
          id,
          label,
          symbol: "key.horizontal",
          value: attached?.id ?? (requirement.required ? CHOOSE : NONE),
          groups: [
            {
              options: [
                requirement.required
                  ? { value: CHOOSE, label: "Choose", disabled: true }
                  : { value: NONE, label: "None" },
                ...choices.map((credential) => ({
                  value: credential.id,
                  label: credential.name,
                })),
              ],
            },
          ],
          onChange: (value) => {
            const others = credentialIds.filter(
              (entry) =>
                !ofService.some((credential) => credential.id === entry),
            );
            onCredentialIds(
              value && value !== NONE ? [...others, value] : others,
            );
          },
          disabled,
        },
      ];
    });
}

/** The inputs of the plugin and credential sections. */
interface SelectionOptions {
  catalog: WorkspaceCatalog;
  organizationId: string | null;
  pluginIds: string[];
  credentialIds: string[];
  onPluginIds: (ids: string[]) => void;
  onCredentialIds: (ids: string[]) => void;
  disabled?: boolean | undefined;
}

/** The options with the evaluated selection the rows are built from. */
type SelectionContext = SelectionOptions & {
  selection: WorkspacePluginSelection<Plugin, Credential>;
};

/** The catalog failed or is loading: one section that says so. */
function catalogStateSection(
  catalog: WorkspaceCatalog,
): NativeFormSection | null {
  if (catalog.error)
    return {
      id: "catalog",
      title: "Plugins & credentials",
      rows: errorRows(
        "catalog",
        catalog.error,
        () => void catalog.reload(),
        catalog.loading,
      ),
    };
  if (catalog.ready) return null;
  return {
    id: "catalog",
    title: "Plugins & credentials",
    rows: [
      {
        kind: "note",
        id: "catalog-loading",
        text: "Loading plugins and credentials…",
        busy: true,
      },
    ],
  };
}

/** Turns a plugin on or off; on, it gets its only matching credential. */
function pluginToggle({
  catalog,
  pluginIds,
  credentialIds,
  onPluginIds,
  onCredentialIds,
  selection,
}: SelectionContext): (id: string) => void {
  return (id) => {
    if (pluginIds.includes(id)) {
      onPluginIds(pluginIds.filter((entry) => entry !== id));
      return;
    }
    onPluginIds([...pluginIds, id]);
    // Attach the only matching credential so nobody has to pick it.
    const plugin = selection.catalog.find((entry) => entry.id === id);
    const attached = plugin
      ? autoAttachCredentials(plugin, credentialIds, catalog.credentials)
      : credentialIds;
    if (attached !== credentialIds) onCredentialIds(attached);
  };
}

function unavailableRow(
  kind: "plugin" | "credential",
  id: string,
  onChange: () => void,
  disabled: boolean | undefined,
): NativeFormRow {
  return {
    kind: "toggle",
    id: `${kind}-${id}`,
    label: `Unavailable ${kind} (${id.slice(0, 8)})`,
    subtitle: "Turn off to save",
    subtitleTone: "danger",
    value: true,
    onChange,
    disabled,
  };
}

function pluginRows(context: SelectionContext): NativeFormRow[] {
  const { catalog, pluginIds, selection, disabled } = context;
  const toggle = pluginToggle(context);
  return [
    ...selection.catalog.flatMap((plugin): NativeFormRow[] => {
      const selected = pluginIds.includes(plugin.id);
      const subtitle = pluginSubtitle(
        plugin,
        selected,
        catalog.credentials,
        selection.selectedCredentials,
      );
      return [
        {
          kind: "toggle",
          id: `plugin-${plugin.id}`,
          label: plugin.name,
          subtitle: subtitle.text,
          subtitleTone: subtitle.tone,
          value: selected,
          onChange: () => {
            toggle(plugin.id);
          },
          disabled,
        },
        ...(selected ? requirementRows(plugin, context) : []),
      ];
    }),
    ...selection.unavailablePluginIds.map((id) =>
      unavailableRow(
        "plugin",
        id,
        () => {
          toggle(id);
        },
        disabled,
      ),
    ),
  ];
}

function credentialRow(
  credential: Credential,
  context: SelectionContext,
): NativeFormRow {
  const { catalog, pluginIds, credentialIds, selection } = context;
  const connected = isCredentialConnected(credential);
  const selected = credentialIds.includes(credential.id);
  const users = selected
    ? pluginsUsingCredential(selection.catalog, pluginIds, credential)
    : [];
  return {
    kind: "toggle",
    id: `credential-${credential.id}`,
    label: credential.name,
    subtitle: [
      credential.service_name,
      credential.scope === "organization" ? "Organization" : "Personal",
      users.length
        ? `Used by ${users.map((plugin) => plugin.name).join(", ")}`
        : null,
      connected ? null : "Reconnect in the web app",
    ]
      .filter(Boolean)
      .join(" · "),
    subtitleTone: connected ? "muted" : "warning",
    value: selected,
    disabled: Boolean(context.disabled) || (!connected && !selected),
    onChange: () => {
      context.onCredentialIds(
        toggleWorkspaceCredentialSelection(
          credentialIds,
          credential,
          catalog.credentials,
        ),
      );
    },
  };
}

function credentialRows(context: SelectionContext): NativeFormRow[] {
  const { credentialIds, onCredentialIds, selection, disabled } = context;
  return [
    ...context.catalog.credentials.map((credential) =>
      credentialRow(credential, context),
    ),
    ...selection.unavailableCredentialIds.map((id) =>
      unavailableRow(
        "credential",
        id,
        () => {
          onCredentialIds(credentialIds.filter((entry) => entry !== id));
        },
        disabled,
      ),
    ),
  ];
}

function selectionSections(context: SelectionContext): NativeFormSection[] {
  const { selection } = context;
  const plugins = pluginRows(context);
  const credentials = credentialRows(context);
  const sections: NativeFormSection[] = [];
  if (plugins.length)
    sections.push({
      id: "plugins",
      title: "Plugins",
      rows: plugins,
      footer: selection.missingRequired.length
        ? "Choose the credentials the selected plugins need before saving."
        : "Skills and tools for agents in this workspace.",
      footerTone: selection.missingRequired.length ? "warning" : "muted",
    });
  sections.push({
    id: "credentials",
    title: "Credentials",
    rows: credentials.length
      ? credentials
      : [
          {
            kind: "note",
            id: "credentials-empty",
            text: "No credentials yet. Add them in Settings → Credentials.",
          },
        ],
    footer: selection.duplicateServiceIds.length
      ? "Choose only one credential per service."
      : "One credential per service; several website logins. Secrets stay on the server.",
    footerTone: selection.duplicateServiceIds.length ? "danger" : "muted",
  });
  return sections;
}

/** Plugin and credential sections plus whether the selection can be saved. */
export function pluginCredentialSections(options: SelectionOptions): {
  sections: NativeFormSection[];
  valid: boolean;
  /** One line for a row linking to these sections; `null` while loading. */
  summary: WorkspaceSelectionSummary | null;
} {
  const { catalog, pluginIds, credentialIds } = options;
  const state = catalogStateSection(catalog);
  if (state)
    return {
      valid: false,
      summary: catalog.error
        ? { text: "Couldn’t load", issue: catalog.error }
        : null,
      sections: [state],
    };
  const selection = evaluateWorkspacePluginSelection({
    plugins: catalog.plugins,
    credentials: catalog.credentials,
    organizationId: options.organizationId,
    pluginIds,
    credentialIds,
  });
  return {
    sections: selectionSections({ ...options, selection }),
    valid: selection.valid,
    summary: workspaceSelectionSummary(selection, pluginIds, credentialIds),
  };
}

/** vCPU, memory and storage steppers within the runner's limits. */
export function resourceRows({
  resources,
  limits,
  onChange,
  disabled,
}: {
  resources: QemuResources;
  limits: QemuResourceLimits;
  onChange: (resources: QemuResources) => void;
  disabled?: boolean;
}): NativeFormRow[] {
  return [
    {
      kind: "stepper",
      id: "vcpus",
      label: "CPU",
      value: resources.vcpus,
      min: limits.minVcpus,
      max: limits.maxVcpus,
      step: 1,
      format: formatVcpus,
      onChange: (vcpus) => {
        onChange({ ...resources, vcpus });
      },
      disabled,
    },
    {
      kind: "stepper",
      id: "memory",
      label: "Memory",
      value: resources.memoryMb,
      min: limits.minMemoryMb,
      max: limits.maxMemoryMb,
      step: memoryStep(resources.memoryMb),
      format: formatMemory,
      onChange: (memoryMb) => {
        onChange({ ...resources, memoryMb });
      },
      disabled,
    },
    {
      kind: "stepper",
      id: "disk",
      label: "Storage",
      value: resources.diskSizeGb,
      min: limits.minDiskSizeGb,
      max: limits.maxDiskSizeGb,
      step: diskStep(resources.diskSizeGb),
      format: formatDisk,
      onChange: (diskSizeGb) => {
        onChange({ ...resources, diskSizeGb });
      },
      disabled,
    },
  ];
}

export function resourcesValid(
  resources: QemuResources,
  limits: QemuResourceLimits,
): boolean {
  return areQemuResourcesValid(resources, limits);
}

/** Common desktop sizes, keeping a custom size set in the web app selectable. */
export function desktopSizeRow({
  width,
  height,
  onChange,
  disabled,
}: {
  width: number;
  height: number;
  onChange: (width: number, height: number) => void;
  disabled?: boolean;
}): NativeFormRow {
  const presets = DESKTOP_PRESETS.some(([w, h]) => w === width && h === height)
    ? DESKTOP_PRESETS
    : [...DESKTOP_PRESETS, [width, height] as [number, number]];
  return {
    kind: "picker",
    id: "desktop",
    label: "Desktop size",
    value: `${String(width)}x${String(height)}`,
    groups: [
      {
        options: presets.map(([w, h]) => ({
          value: `${String(w)}x${String(h)}`,
          label: `${String(w)} × ${String(h)}`,
        })),
      },
    ],
    onChange: (value) => {
      const [w, h] = value.split("x").map(Number);
      if (w && h) onChange(w, h);
    },
    disabled,
  };
}
