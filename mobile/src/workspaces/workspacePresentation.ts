/**
 * How workspaces read in the native list and detail screens: grouping, status
 * dots, subtitles, menus and resource formatting. Lifecycle rules come from
 * `@opencuria/chat-core`; this file only decides presentation.
 */
import {
  describeDiskUsage,
  formatStorageBytes,
  isDiskUsageStale,
} from "@opencuria/chat-core/workspaceDisk";
import {
  getWorkspaceActionAvailability,
  workspaceOperationLabel,
  workspaceStatusLabel,
  workspaceStatusTone,
  type WorkspaceActionAvailability,
  type WorkspaceStatusTone,
} from "@opencuria/chat-core/workspaceLifecycle";
import { formatTimeAgo } from "@opencuria/chat-core/conversationGroups";
import {
  versionLabel,
  workspaceRecreateOptions,
} from "@opencuria/chat-core/imageVersions";
import {
  workspaceWindowsView,
  type WindowsLicenseTone,
} from "@opencuria/chat-core/windowsLicense";
import {
  isOwnWorkspace,
  sharedByLabel,
  workspaceAllows,
} from "@opencuria/chat-core/workspaceAccess";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NativeSymbol } from "../ui/controls.types";
import type { NativeMenuAction } from "../ui/NativeMenu";
import type { NativeFormStatus, NativeFormTone } from "../ui/NativeForm.types";

type WorkspaceGroupId = "running" | "stopped" | "unavailable" | "removed";

export interface WorkspaceGroup {
  id: WorkspaceGroupId;
  title: string;
  workspaces: Workspace[];
}

/** Everything the screens show about one workspace's state. */
export interface WorkspaceState {
  tone: WorkspaceStatusTone;
  label: string;
  busy: boolean;
  actions: WorkspaceActionAvailability;
  /** Persisted transition such as "Starting…", or null at rest. */
  operation: string | null;
}

const GROUP_TITLES: Record<WorkspaceGroupId, string> = {
  running: "Running",
  stopped: "Stopped",
  unavailable: "Unavailable",
  removed: "Removed",
};

const GROUP_OF_TONE: Record<WorkspaceStatusTone, WorkspaceGroupId> = {
  running: "running",
  busy: "running",
  stopped: "stopped",
  attention: "unavailable",
  error: "unavailable",
  offline: "unavailable",
  removed: "removed",
};

export function workspaceState(workspace: Workspace): WorkspaceState {
  const operation = workspaceOperationLabel(workspace);
  const tone = workspaceStatusTone(workspace, operation);
  return {
    tone,
    label: workspaceStatusLabel(workspace, operation),
    busy:
      Boolean(operation && !workspace.intervention_required) ||
      (workspace.status === "running" &&
        workspace.runner_online &&
        workspace.has_active_session),
    actions: getWorkspaceActionAvailability(workspace),
    operation,
  };
}

/** Whether a workspace's name or id contains `needle` (lowercase). */
function matchesQuery(workspace: Workspace, needle: string): boolean {
  return (
    !needle ||
    workspace.name.toLowerCase().includes(needle) ||
    workspace.id.toLowerCase().includes(needle)
  );
}

/**
 * Running (and transitioning) workspaces first, then stopped, then those that
 * cannot run right now; removed ones only on request. Names sort A–Z.
 */
export function groupWorkspaces(
  workspaces: readonly Workspace[],
  {
    query = "",
    showRemoved = false,
  }: { query?: string; showRemoved?: boolean } = {},
): WorkspaceGroup[] {
  const needle = query.trim().toLowerCase();
  const groups = new Map<WorkspaceGroupId, Workspace[]>();
  for (const workspace of workspaces) {
    if (!matchesQuery(workspace, needle)) continue;
    const group = GROUP_OF_TONE[workspaceState(workspace).tone];
    if (group === "removed" && !showRemoved) continue;
    groups.set(group, [...(groups.get(group) ?? []), workspace]);
  }
  return (["running", "stopped", "unavailable", "removed"] as const).flatMap(
    (id) => {
      const rows = groups.get(id);
      if (!rows?.length) return [];
      return [
        {
          id,
          title: GROUP_TITLES[id],
          workspaces: [...rows].sort((left, right) =>
            left.name.localeCompare(right.name, undefined, {
              sensitivity: "base",
            }),
          ),
        },
      ];
    },
  );
}

/** Workspaces whose chats can no longer be opened. */
const CLOSED_STATUSES = new Set(["deleted", "deleting", "pending_deletion"]);

/**
 * The new-chat workspace menu: the list's order, and a workspace's status
 * only when it is not simply running. Workspaces shared for previews only
 * take no chats.
 */
export function workspacePickerActions(
  workspaces: readonly Workspace[],
  activeWorkspaceId: string | null,
): NativeMenuAction[] {
  return groupWorkspaces(workspaces).flatMap((group) =>
    group.workspaces
      .filter(
        (workspace) =>
          !CLOSED_STATUSES.has(workspace.status) &&
          workspaceAllows(workspace, "use"),
      )
      .map((workspace) => {
        const state = workspaceState(workspace);
        return {
          id: workspace.id,
          title: workspace.name,
          ...(state.tone === "running" ? {} : { subtitle: state.label }),
          selected: workspace.id === activeWorkspaceId,
        };
      }),
  );
}

/**
 * Status dot of a workspace: running, needs attention, failed or idle.
 * Transitions and busy chats show a spinner instead, so they get none.
 */
export function workspaceStatus(
  tone: WorkspaceStatusTone,
): NativeFormStatus | undefined {
  switch (tone) {
    case "running":
      return "positive";
    case "attention":
      return "attention";
    case "error":
      return "critical";
    case "busy":
      return undefined;
    default:
      return "neutral";
  }
}

export function workspaceSymbol(tone: WorkspaceStatusTone): NativeSymbol {
  return tone === "error" || tone === "attention"
    ? "exclamationmark.triangle"
    : "server.rack";
}

export function statusTextTone(tone: WorkspaceStatusTone): NativeFormTone {
  if (tone === "error") return "danger";
  if (tone === "attention") return "warning";
  return "muted";
}

/** "name · v3", or the image name when the workspace has no version. */
export function workspaceImageLabel(workspace: Workspace): string | null {
  return (
    versionLabel(workspace.base_image) ?? workspace.base_image_name ?? null
  );
}

const LICENSE_TONES: Record<WindowsLicenseTone, NativeFormTone> = {
  ok: "success",
  busy: "accent",
  attention: "warning",
  muted: "muted",
};

/** "Windows · Activated" for Windows workspaces; null for Linux. */
export function workspaceSystem(
  workspace: Workspace,
): { text: string; tone: NativeFormTone } | null {
  const view = workspaceWindowsView(workspace);
  if (!view) return null;
  return {
    text: view.text,
    tone: view.license ? LICENSE_TONES[view.license.tone] : "muted",
  };
}

/** Storage almost full, as a short warning; null when there is room. */
function storageWarning(workspace: Workspace): string | null {
  const usage = workspace.disk_usage;
  if (!usage || workspace.status === "deleted") return null;
  const view = describeDiskUsage(usage);
  return view.level === "ok" ? null : `Storage ${String(view.percent)}% full`;
}

/**
 * One line under the name: status, image (or who shares the workspace) and
 * any storage warning.
 */
export function workspaceSubtitle(
  workspace: Workspace,
  state: WorkspaceState = workspaceState(workspace),
): { text: string; tone: NativeFormTone } {
  const warning = storageWarning(workspace);
  const parts = [
    state.label,
    sharedByLabel(workspace) ?? workspaceImageLabel(workspace),
    warning,
  ].filter((part): part is string => Boolean(part));
  return {
    text: parts.join(" · "),
    tone: warning ? "warning" : statusTextTone(state.tone),
  };
}

/** Storage meter of the detail screen; null before the first measurement. */
export function workspaceStorage(
  workspace: Workspace,
  now = Date.now(),
): { value: number; label: string; tone: NativeFormTone } | null {
  const usage = workspace.disk_usage;
  if (!usage || workspace.status === "deleted") return null;
  const view = describeDiskUsage(usage);
  const stale =
    workspace.status !== "running" || isDiskUsageStale(usage, now)
      ? ` · ${formatTimeAgo(usage.observed_at, now)} ago`
      : "";
  return {
    value: view.percent / 100,
    label: `${formatStorageBytes(view.freeBytes)} free of ${formatStorageBytes(view.capacityBytes)}${stale}`,
    tone:
      view.level === "critical"
        ? "danger"
        : view.level === "warning"
          ? "warning"
          : "muted",
  };
}

/** "Stops in 4 min" when the idle timer is about to stop a running workspace. */
export function autoStopLabel(
  workspace: Workspace,
  now = Date.now(),
): string | null {
  if (!workspace.auto_stop_at || workspace.status !== "running") return null;
  const remaining = new Date(workspace.auto_stop_at).getTime() - now;
  if (remaining <= 0 || remaining > 10 * 60 * 1000) return null;
  return `Stops in ${String(Math.max(1, Math.round(remaining / 60000)))} min`;
}

export function formatMemory(megabytes: number): string {
  return megabytes >= 1024 && megabytes % 1024 === 0
    ? `${String(megabytes / 1024)} GiB`
    : megabytes >= 1024
      ? `${(megabytes / 1024).toFixed(1)} GiB`
      : `${String(megabytes)} MiB`;
}

export function formatDisk(gigabytes: number): string {
  return `${String(gigabytes)} GiB`;
}

export function formatVcpus(count: number): string {
  return `${String(count)} vCPU${count === 1 ? "" : "s"}`;
}

/** Memory steps: 512 MiB below 4 GiB, whole GiB above. */
export function memoryStep(megabytes: number): number {
  return megabytes < 4096 ? 512 : 1024;
}

/** Disk steps: 5 GiB below 100 GiB, 10 GiB above. */
export function diskStep(gigabytes: number): number {
  return gigabytes < 100 ? 5 : 10;
}

/** Title of the reset action: an update when a newer image version exists. */
export function resetActionTitle(workspace: Workspace): string {
  const update = workspaceRecreateOptions(workspace).find(
    (option) => option.kind === "update",
  );
  return update
    ? `Update to v${String(update.version ?? "?")}`
    : "Reset workspace";
}

/**
 * Reset is offered for workspaces based on a tracked image, as in the
 * webapp, to those who manage them.
 */
export function canRecreate(workspace: Workspace): boolean {
  return (
    workspaceAllows(workspace, "manage") &&
    Boolean(workspace.base_image ?? workspace.pending_base_image) &&
    workspace.runner_online &&
    ["running", "stopped", "failed"].includes(workspace.status)
  );
}

/**
 * The image of a workspace when a newer version of it waits for those who
 * manage the workspace; null otherwise.
 */
export function availableImageUpdate(
  workspace: Workspace,
): Workspace["base_image"] {
  const base = workspace.base_image;
  return base?.update_available &&
    !workspace.pending_base_image &&
    workspaceAllows(workspace, "manage")
    ? base
    : null;
}

/** Start or stop, for those who manage the workspace; null for the others. */
export function powerAction(
  workspace: Workspace,
  { actions }: WorkspaceState,
): {
  id: string;
  title: string;
  symbol: NativeSymbol;
  disabled: boolean;
} | null {
  if (!workspaceAllows(workspace, "manage")) return null;
  return workspace.status === "running" && workspace.runner_online
    ? {
        id: "stop",
        title: "Stop",
        symbol: "stop.fill",
        disabled: !actions.stop,
      }
    : {
        id: "start",
        title: "Start",
        symbol: "play.fill",
        disabled: !actions.start,
      };
}

/** Capture, reset and removal: each only for those who may ever take it. */
function changeActions(
  workspace: Workspace,
  { actions }: WorkspaceState,
): NativeMenuAction[] {
  const capture: NativeMenuAction = {
    id: "capture",
    title: "Capture image",
    symbol: "camera",
    disabled: !actions.capture,
  };
  const reset: NativeMenuAction = {
    id: "reset",
    title: resetActionTitle(workspace),
    symbol: "arrow.counterclockwise",
    disabled: !actions.reset,
  };
  const remove: NativeMenuAction = {
    id: "remove",
    title:
      workspace.status === "delete_failed"
        ? "Retry removal"
        : "Remove workspace",
    symbol: "trash",
    destructive: true,
    disabled: !actions.remove,
  };
  return [
    ...(isOwnWorkspace(workspace) ? [capture] : []),
    ...(canRecreate(workspace) ? [reset] : []),
    ...(workspaceAllows(workspace, "manage") ? [remove] : []),
  ];
}

/**
 * The full action menu of a workspace row, as in the webapp's "…" menu.
 * Members see only what their access to a shared workspace lets them do.
 */
export function workspaceMenuActions(
  workspace: Workspace,
  state: WorkspaceState,
  { canOpenChat }: { canOpenChat: boolean },
): NativeMenuAction[] {
  if (workspace.status === "deleted") return [];
  const open: NativeMenuAction = {
    id: "open",
    title: "Open chat",
    symbol: "bubble.left",
    disabled: !canOpenChat,
  };
  const power = powerAction(workspace, state);
  return [
    ...(workspaceAllows(workspace, "use") ? [open] : []),
    ...(power ? [power] : []),
    workspaceAllows(workspace, "manage")
      ? { id: "details", title: "Edit workspace", symbol: "pencil" }
      : { id: "details", title: "Details", symbol: "info.circle" },
    ...changeActions(workspace, state),
  ];
}
