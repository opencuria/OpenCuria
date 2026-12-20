/**
 * The sections of the workspace detail sheet: status with quick actions,
 * test logins, name, sharing, plugins and credentials, resources and
 * removal. Members see only what their access to a shared workspace lets
 * them do.
 */
import { formatTimeAgo } from "@opencuria/chat-core/conversationGroups";
import {
  isOwnWorkspace,
  sharedByLabel,
  sharingReachesCredentials,
  workspaceAllows,
  WORKSPACE_SHARING_OPTIONS,
} from "@opencuria/chat-core/workspaceAccess";
import type { WorkspaceSettingsForm } from "@opencuria/chat-core/workspaceCreation";
import type { QemuResourceLimits } from "@opencuria/chat-core/workspaceCreation";
import type { WorkspaceSelectionSummary } from "@opencuria/chat-core/workspaceConfiguration";
import type { Runner } from "@opencuria/client/types/runners";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type {
  NativeFormQuickAction,
  NativeFormRow,
  NativeFormSection,
} from "../ui/NativeForm.types";
import { desktopSizeRow, resourceRows } from "./workspaceFormSections";
import {
  autoStopLabel,
  availableImageUpdate,
  canRecreate,
  powerAction,
  resetActionTitle,
  statusTextTone,
  workspaceImageLabel,
  workspaceStatus,
  workspaceStorage,
  workspaceSymbol,
  workspaceSystem,
  type WorkspaceState,
} from "./workspacePresentation";

/** Route of the pushed "Plugins & Credentials" page. */
export const ACCESS_ROUTE = "access";

/** Route of the pushed "Test logins" page. */
export const TEST_LOGINS_ROUTE = "test-logins";

/** What the sections are built from. */
export interface DetailContext {
  workspace: Workspace;
  state: WorkspaceState;
  runner: Runner | undefined;
  limits: QemuResourceLimits;
  form: WorkspaceSettingsForm;
  edit: (next: Partial<WorkspaceSettingsForm>) => void;
  /** Settings can change now. */
  editable: boolean;
  canOpenChat: boolean;
  summary: WorkspaceSelectionSummary | null;
  onQuickAction: (id: string) => void;
  onRemove: () => void;
}

function resetAction(
  workspace: Workspace,
  state: WorkspaceState,
): NativeFormQuickAction[] {
  if (!canRecreate(workspace)) return [];
  const update = resetActionTitle(workspace).startsWith("Update");
  return [
    {
      id: "reset",
      title: update ? "Update" : "Reset",
      symbol: update ? "arrow.triangle.2.circlepath" : "arrow.counterclockwise",
      disabled: !state.actions.reset,
    },
  ];
}

/** Chat, start or stop, capture and reset, as far as the access goes. */
function quickActions({
  workspace,
  state,
  canOpenChat,
}: DetailContext): NativeFormQuickAction[] {
  const chat: NativeFormQuickAction = {
    id: "open",
    title: "Chat",
    symbol: "bubble.left.fill",
    disabled: !canOpenChat,
  };
  const capture: NativeFormQuickAction = {
    id: "capture",
    title: "Capture",
    symbol: "camera",
    disabled: !state.actions.capture,
  };
  const power = powerAction(workspace, state);
  return [
    ...(workspaceAllows(workspace, "use") ? [chat] : []),
    ...(power ? [power] : []),
    ...(isOwnWorkspace(workspace) ? [capture] : []),
    ...resetAction(workspace, state),
  ];
}

/** Why the workspace needs attention, if it does. */
function workspaceProblem(workspace: Workspace): string | null {
  if (workspace.intervention_required)
    return workspace.runner_online
      ? "Checking an interrupted operation. Actions unlock after recovery."
      : "Runner offline. Recovery continues when it reconnects.";
  if (workspace.status === "delete_failed" && workspace.delete_last_error)
    return workspace.delete_last_error;
  if (workspace.status === "failed" && workspace.lifecycle_diagnostic)
    return workspace.lifecycle_diagnostic;
  return null;
}

function problemRows(workspace: Workspace): NativeFormRow[] {
  const problem = workspaceProblem(workspace);
  return problem
    ? [
        {
          kind: "note",
          id: "problem",
          text: problem,
          tone: "danger",
          symbol: "exclamationmark.triangle",
        },
      ]
    : [];
}

function imageRows(workspace: Workspace): NativeFormRow[] {
  const system = workspaceSystem(workspace);
  const update = availableImageUpdate(workspace);
  return [
    {
      kind: "value",
      id: "image",
      label: "Image",
      value: workspaceImageLabel(workspace) ?? "—",
    },
    ...(system
      ? [
          {
            kind: "value" as const,
            id: "system",
            label: "System",
            value: system.text,
            tone: system.tone,
          },
        ]
      : []),
    ...(update
      ? [
          {
            kind: "value" as const,
            id: "update",
            label: "Update",
            value: `v${String(update.latest_version ?? "?")} available`,
            tone: "accent" as const,
          },
        ]
      : []),
  ];
}

function activityRows(workspace: Workspace): NativeFormRow[] {
  const storage = workspaceStorage(workspace);
  const active = workspace.last_activity_at;
  return [
    ...(storage
      ? [
          {
            kind: "gauge" as const,
            id: "storage",
            label: "Storage",
            value: storage.value,
            valueLabel: storage.label,
            tone: storage.tone,
          },
        ]
      : []),
    ...(active
      ? [
          {
            kind: "value" as const,
            id: "activity",
            label: "Last active",
            value:
              formatTimeAgo(active) === "now"
                ? "Just now"
                : `${formatTimeAgo(active)} ago`,
          },
        ]
      : []),
  ];
}

function statusRows({ workspace, runner }: DetailContext): NativeFormRow[] {
  return [
    ...problemRows(workspace),
    ...imageRows(workspace),
    {
      kind: "value",
      id: "runner",
      label: "Runner",
      value: workspace.runner_online
        ? (runner?.name ?? "Online")
        : `${runner?.name ?? "Runner"} · offline`,
      tone: workspace.runner_online ? "muted" : "warning",
    },
    ...activityRows(workspace),
  ];
}

function headerSection(context: DetailContext): NativeFormSection {
  const { workspace, state } = context;
  return {
    id: "header",
    rows: [
      {
        kind: "header",
        id: "workspace-header",
        title: workspace.name,
        subtitle: [
          state.label,
          sharedByLabel(workspace),
          autoStopLabel(workspace),
        ]
          .filter(Boolean)
          .join(" · "),
        subtitleTone: statusTextTone(state.tone),
        status: workspaceStatus(state.tone),
        symbol: workspaceSymbol(state.tone),
        busy: state.busy,
        actions: quickActions(context),
        onAction: context.onQuickAction,
      },
    ],
  };
}

/** How far the owner shares the workspace, with what members then reach. */
function sharingSection({
  form,
  edit,
  editable,
}: DetailContext): NativeFormSection {
  const current = WORKSPACE_SHARING_OPTIONS.find(
    (option) => option.value === form.sharing,
  );
  return {
    id: "sharing",
    rows: [
      {
        kind: "picker",
        id: "sharing-level",
        label: "Sharing",
        value: form.sharing,
        groups: [
          {
            options: WORKSPACE_SHARING_OPTIONS.map(({ value, label }) => ({
              value,
              label,
            })),
          },
        ],
        onChange: (value) => {
          const chosen = WORKSPACE_SHARING_OPTIONS.find(
            (option) => option.value === value,
          );
          if (chosen) edit({ sharing: chosen.value });
        },
        disabled: !editable,
      },
    ],
    footer: [
      current?.description,
      sharingReachesCredentials(form.sharing)
        ? "They work with its credentials and plugins."
        : null,
    ]
      .filter(Boolean)
      .join(" "),
  };
}

/** Sharing, plugins and credentials: the owner's alone. */
function ownerSections(context: DetailContext): NativeFormSection[] {
  if (!isOwnWorkspace(context.workspace)) return [];
  const { summary } = context;
  return [
    sharingSection(context),
    {
      id: "access",
      rows: [
        {
          kind: "link",
          id: "access-link",
          title: "Plugins & Credentials",
          symbol: "puzzlepiece.extension",
          subtitle: summary ? (summary.issue ?? summary.text) : "Loading…",
          subtitleTone: summary?.issue ? "warning" : "muted",
          busy: !summary,
          route: ACCESS_ROUTE,
        },
      ],
    },
  ];
}

/** The test accounts of the workspace's apps, for those who use it. */
function testLoginsSections({ workspace }: DetailContext): NativeFormSection[] {
  if (!workspaceAllows(workspace, "use")) return [];
  return [
    {
      id: "test-logins",
      rows: [
        {
          kind: "link",
          id: "test-logins-link",
          title: "Test logins",
          symbol: "person.badge.key",
          route: TEST_LOGINS_ROUTE,
        },
      ],
    },
  ];
}

function settingsSections(context: DetailContext): NativeFormSection[] {
  const { form, edit, editable, limits } = context;
  return [
    {
      id: "general",
      rows: [
        {
          kind: "text",
          id: "name",
          label: "Name",
          placeholder: "Name, e.g. billing-service",
          value: form.name,
          onChange: (name) => {
            edit({ name });
          },
          disabled: !editable,
        },
      ],
      footer: editable
        ? undefined
        : "Settings can be changed while the workspace is running or stopped and its runner is online.",
    },
    ...ownerSections(context),
    {
      id: "resources",
      title: "Resources",
      rows: [
        ...resourceRows({
          resources: form,
          limits,
          onChange: (resources) => {
            edit(resources);
          },
          disabled: !editable,
        }),
        desktopSizeRow({
          width: form.desktopWidth,
          height: form.desktopHeight,
          onChange: (desktopWidth, desktopHeight) => {
            edit({ desktopWidth, desktopHeight });
          },
          disabled: !editable,
        }),
      ],
      footer:
        "Changing CPU, memory or storage restarts a running workspace. The desktop size applies the next time the desktop starts.",
    },
  ];
}

function removeSection({
  workspace,
  state,
  onRemove,
}: DetailContext): NativeFormSection {
  return {
    id: "danger",
    rows: [
      {
        kind: "button",
        id: "remove",
        title:
          workspace.status === "delete_failed"
            ? "Retry removal"
            : "Remove workspace",
        symbol: "trash",
        destructive: true,
        disabled: !state.actions.remove,
        onPress: onRemove,
      },
    ],
    footer: `Created ${new Date(workspace.created_at).toLocaleDateString()}`,
  };
}

/**
 * Every section of the sheet's root page. Settings and removal need the
 * management of the workspace; mobile has no previews, so a workspace shared
 * for them only points to the web app.
 */
export function detailSections(context: DetailContext): NativeFormSection[] {
  const { workspace } = context;
  return [
    headerSection(context),
    {
      id: "status",
      title: "Status",
      rows: statusRows(context),
      footer: workspaceAllows(workspace, "use")
        ? undefined
        : "Open its web previews in the web app.",
    },
    ...testLoginsSections(context),
    ...(workspaceAllows(workspace, "manage")
      ? [...settingsSections(context), removeSection(context)]
      : []),
  ];
}
