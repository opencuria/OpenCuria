/** Sections of the runner page: load, inventory, activities and images. */
import { workspaceAllows } from "@opencuria/chat-core/workspaceAccess";
import { formatStorageBytes } from "@opencuria/chat-core/workspaceDisk";
import type {
  Runner,
  RunnerActivity,
  RunnerStorage,
  RunnerStorageGeneration,
  RunnerSystemMetrics,
} from "@opencuria/client/types/runners";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { NativeMenuAction } from "../../../ui/NativeMenu";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { errorRows } from "../../../ui/formStates";
import { count, firstText, formatRelative } from "../../format";
import { route } from "../../routes";
import { deletionRoute } from "../DeletionPage";
import { ACTIVITY_GROUPS, percent, usageTone } from "./runners";

const HISTORY_LIMIT = 10;
const DELETING = new Set(["pending_deletion", "deleting", "deleted"]);
const OPERATION = "operation:";
const OPEN = "open:";

/** "node-dev · v3" for a generation. */
function generationTitle(generation: RunnerStorageGeneration): string {
  const name = firstText(generation.line_name) ?? generation.name;
  return generation.generation
    ? `${name} · v${String(generation.generation)}`
    : name;
}

/** Whether the latest complete inventory arrived after a scan was requested. */
export function scanFinished(
  storage: RunnerStorage | undefined,
  requestedAt: string,
): boolean {
  if (!storage?.latest_complete) return false;
  return storage.runtimes.every(
    (runtime) =>
      runtime.fresh &&
      runtime.received_at !== null &&
      runtime.received_at > requestedAt,
  );
}

/** A usage gauge: `used` of `total`, colored by how full it is. */
function usageGauge(
  id: string,
  label: string,
  used: number,
  total: number,
): NativeFormRow {
  return {
    kind: "gauge",
    id,
    label,
    value: total ? used / total : 0,
    valueLabel: `${formatStorageBytes(used)} of ${formatStorageBytes(total)}`,
    tone: usageTone(percent(used, total)),
  };
}

/** CPU, memory and storage of the host's latest sample. */
export function resourceSections(
  sample: RunnerSystemMetrics | null | undefined,
): NativeFormSection[] {
  if (!sample) return [];
  return [
    {
      id: "resources",
      title: "Resources",
      footer: `Host sample · ${formatRelative(sample.timestamp)}`,
      rows: [
        {
          kind: "gauge",
          id: "cpu",
          label: "CPU",
          value: sample.cpu_usage_percent / 100,
          valueLabel: `${String(Math.round(sample.cpu_usage_percent))}%`,
          tone: usageTone(sample.cpu_usage_percent),
        },
        usageGauge(
          "ram",
          "Memory",
          sample.ram_used_bytes,
          sample.ram_total_bytes,
        ),
        usageGauge(
          "disk",
          "Storage",
          sample.disk_used_bytes,
          sample.disk_total_bytes,
        ),
      ],
    },
  ];
}

/** The inventory scan the page asked for, and what is in flight. */
export interface InventoryState {
  storage: {
    data: RunnerStorage | undefined;
    error: string | null;
    loading: boolean;
    reload: () => Promise<void>;
  };
  scanning: boolean;
  busy: string | null;
  online: boolean;
  refresh: () => void;
}

function inventoryFooter({
  storage,
  scanning,
}: InventoryState): string | undefined {
  if (scanning) return "Scan queued · waiting for a new complete inventory.";
  const data = storage.data;
  if (!data) return undefined;
  const collected = data.runtimes
    .map((runtime) => runtime.collected_at)
    .filter((value): value is string => Boolean(value))
    .sort()
    .at(-1);
  const when = collected
    ? ` · collected ${formatRelative(collected).toLowerCase()}`
    : "";
  return `${data.latest_complete ? "Complete" : "Partial or unavailable"} inventory${when}. Image sizes are not filesystem usage.`;
}

/** Filesystem usage of the runner's runtimes and the inventory scan. */
export function inventorySection(state: InventoryState): NativeFormSection {
  const { storage, scanning, busy } = state;
  const filesystems =
    storage.data?.runtimes.flatMap((runtime) => runtime.filesystems) ?? [];
  return {
    id: "inventory",
    title: "Inventory",
    footer: inventoryFooter(state),
    rows: [
      ...(storage.error
        ? errorRows(
            "inventory",
            storage.error,
            () => void storage.reload(),
            storage.loading,
          )
        : []),
      ...filesystems.map((filesystem, index) =>
        usageGauge(
          `filesystem-${String(index)}`,
          filesystem.path,
          filesystem.used_bytes,
          filesystem.capacity_bytes,
        ),
      ),
      {
        kind: "button",
        id: "refresh-inventory",
        title: scanning ? "Scan queued" : "Refresh inventory",
        symbol: "arrow.clockwise",
        busy: busy === "scan" || scanning,
        disabled: Boolean(busy) || scanning || !state.online,
        onPress: state.refresh,
      },
    ],
  };
}

/** What the activity and image rows do. */
export interface RunnerHandlers {
  runner: Runner;
  workspaces: Workspace[];
  push: (route: string) => void;
  cancelDeletion: (activity: RunnerActivity) => void;
  rebuild: (generation: RunnerStorageGeneration, definitionId: string) => void;
  openWorkspace: (workspace: Workspace) => void;
}

function activityActions(activity: RunnerActivity): NativeMenuAction[] {
  const cancel: NativeMenuAction[] =
    activity.kind === "deletion" && activity.state !== "history"
      ? [{ id: "cancel", title: "Cancel request", symbol: "xmark.circle.fill" }]
      : [];
  return [
    ...cancel,
    ...activity.operation_ids.map((operationId, index) => ({
      id: `${OPERATION}${operationId}`,
      title:
        activity.operation_ids.length > 1
          ? `Check operation ${String(index + 1)}`
          : "Check status",
      symbol: "info.circle" as const,
    })),
  ];
}

function activityRow(
  activity: RunnerActivity,
  handlers: RunnerHandlers,
): NativeFormRow {
  return {
    kind: "item",
    id: `activity-${activity.id}`,
    title: `${activity.target_name} · ${activity.title}`,
    subtitle: [activity.summary, formatRelative(activity.created_at)]
      .filter(Boolean)
      .join(" · "),
    subtitleTone: activity.state === "attention" ? "warning" : "muted",
    busy: activity.state === "active",
    actions: activityActions(activity),
    onAction: (id) => {
      if (id === "cancel") handlers.cancelDeletion(activity);
      else if (id.startsWith(OPERATION))
        handlers.push(route("runner-operation", id.slice(OPERATION.length)));
    },
  };
}

/** Activities by state: attention first, then in progress, then history. */
export function activitySections(
  activities: RunnerActivity[],
  handlers: RunnerHandlers,
): NativeFormSection[] {
  return ACTIVITY_GROUPS.map(({ state, title }): NativeFormSection => {
    const entries = activities.filter((activity) => activity.state === state);
    const history = state === "history";
    return {
      id: `activities-${state}`,
      title: `${title} · ${String(entries.length)}`,
      footer:
        history && entries.length > HISTORY_LIMIT
          ? `Showing the latest ${String(HISTORY_LIMIT)} entries.`
          : undefined,
      rows: (history ? entries.slice(0, HISTORY_LIMIT) : entries).map(
        (activity) => activityRow(activity, handlers),
      ),
    };
  }).filter((section) => section.rows.length);
}

function generationSubtitle(generation: RunnerStorageGeneration): string {
  const deleting = DELETING.has(generation.status);
  const origin = generation.captured_image_id
    ? generation.owner_label || "Capture"
    : (firstText(generation.definition_name) ?? "Unknown definition");
  const state = generation.is_current
    ? "Current default"
    : generation.is_pending
      ? "Pending"
      : "";
  return [
    origin,
    state,
    formatStorageBytes(generation.size_bytes),
    count(generation.dependencies.length, "dependent"),
    deleting ? generation.status.replaceAll("_", " ") : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

/**
 * Only workspaces you chat in can be opened (your own and those shared for
 * use); their names come from your list.
 */
function openableWorkspaces(workspaces: Workspace[]): Workspace[] {
  return workspaces.filter((workspace) => workspaceAllows(workspace, "use"));
}

function openActions(
  generation: RunnerStorageGeneration,
  workspaces: Workspace[],
): NativeMenuAction[] {
  return openableWorkspaces(workspaces)
    .filter((workspace) =>
      generation.dependencies.some(
        (dependent) => dependent.id === workspace.id,
      ),
    )
    .map((workspace) => ({
      id: `${OPEN}${workspace.id}`,
      title: `Open ${workspace.name}`,
      symbol: "bubble.left",
    }));
}

function generationActions(
  generation: RunnerStorageGeneration,
  workspaces: Workspace[],
): NativeMenuAction[] {
  const live = !DELETING.has(generation.status);
  const current = live && generation.is_current;
  const actions: NativeMenuAction[] = [];
  if (current && generation.definition_id)
    actions.push({
      id: "rebuild",
      title: "Build new generation",
      symbol: "hammer",
    });
  actions.push(...openActions(generation, workspaces));
  if (live)
    actions.push({
      id: "delete",
      title: "Delete this generation",
      symbol: "trash",
      destructive: true,
    });
  if (current && generation.build_job_id)
    actions.push({
      id: "delete-assignment",
      title: "Delete runner assignment",
      symbol: "trash",
      destructive: true,
    });
  return actions;
}

/** Runs one action of an image's menu. */
function onGenerationAction(
  generation: RunnerStorageGeneration,
  id: string,
  handlers: RunnerHandlers,
): void {
  const { definition_id: definitionId, build_job_id: jobId } = generation;
  if (id === "rebuild" && definitionId)
    handlers.rebuild(generation, definitionId);
  else if (id === "delete")
    handlers.push(
      deletionRoute(
        { target_type: "image", target_id: generation.id },
        generationTitle(generation),
      ),
    );
  else if (id === "delete-assignment" && jobId)
    handlers.push(
      deletionRoute(
        { target_type: "assignment", target_id: jobId },
        `${generation.definition_name ?? generation.name} on ${handlers.runner.name}`,
      ),
    );
  else if (id.startsWith(OPEN)) {
    const workspace = openableWorkspaces(handlers.workspaces).find(
      (entry) => entry.id === id.slice(OPEN.length),
    );
    if (workspace) handlers.openWorkspace(workspace);
  }
}

/** Base and build images, then captured ones; long-press for actions. */
export function imageSections(
  generations: RunnerStorageGeneration[],
  handlers: RunnerHandlers,
): NativeFormSection[] {
  const groups: [string, RunnerStorageGeneration[]][] = [
    [
      "Base and build images",
      generations.filter((entry) => !entry.captured_image_id),
    ],
    ["Captured images", generations.filter((entry) => entry.captured_image_id)],
  ];
  return groups
    .filter(([, entries]) => entries.length)
    .map(([title, entries]) => ({
      id: `images-${title}`,
      title,
      footer: "Long-press an image for its actions.",
      rows: entries.map(
        (generation): NativeFormRow => ({
          kind: "item",
          id: `generation-${generation.id}`,
          title: generationTitle(generation),
          subtitle: generationSubtitle(generation),
          actions: generationActions(generation, handlers.workspaces),
          onAction: (id) => {
            onGenerationAction(generation, id, handlers);
          },
        }),
      ),
    }));
}
