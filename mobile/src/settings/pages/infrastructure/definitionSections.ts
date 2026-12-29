/** Sections of the image definition page: recipe, builds per runner, deletion. */
import {
  getDefinitionStatus,
  getRunnerBuildActions,
  getRunnerBuildStatus,
  type DefinitionActions,
  type RunnerBuildActionId,
} from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { ImageDefinition } from "@opencuria/client/types/images";
import type { Runner } from "@opencuria/client/types/runners";
import type { NativeMenuAction } from "../../../ui/NativeMenu";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import type { NativeSymbol } from "../../../ui/controls.types";
import { deletionRoute } from "../DeletionPage";
import {
  canDeleteVersion,
  nativeTone,
  versionName,
  versionRow,
} from "./images";
import type { ListedBuild } from "./resources";
import { canManageImageBuild } from "@opencuria/chat-core/runnerAccess";

const ACTION_SYMBOLS: Record<RunnerBuildActionId, NativeSymbol> = {
  build: "hammer",
  retry: "arrow.clockwise",
  rebuild: "arrow.clockwise",
  activate: "play.fill",
  deactivate: "pause.fill",
  remove: "trash",
  retry_remove: "trash",
  view_log: "doc.text",
};

/** The definition's menu entries, each offered when its action is allowed. */
const MENU: {
  allowed: keyof DefinitionActions;
  action: NativeMenuAction;
}[] = [
  {
    allowed: "canDuplicate",
    action: {
      id: "duplicate",
      title: "Duplicate",
      symbol: "plus.square.on.square",
    },
  },
  {
    allowed: "canEdit",
    action: { id: "edit", title: "Edit", symbol: "pencil" },
  },
  {
    allowed: "canEnable",
    action: { id: "enable", title: "Enable", symbol: "play.fill" },
  },
  {
    allowed: "canRestore",
    action: {
      id: "restore",
      title: "Restore",
      symbol: "arrow.counterclockwise",
    },
  },
];

/** The menu of an admin; members have none. */
export function definitionMenu(
  actions: DefinitionActions,
  isAdmin: boolean,
): NativeMenuAction[] {
  if (!isAdmin) return [];
  return MENU.filter(({ allowed }) => actions[allowed]).map(
    ({ action }) => action,
  );
}

/** Status, base distro and packages; a failed deletion's reason below. */
export function recipeSection(definition: ImageDefinition): NativeFormSection {
  const status = getDefinitionStatus(definition);
  return {
    id: "recipe",
    footer: definition.delete_last_error || definition.description || undefined,
    footerTone: definition.delete_last_error ? "danger" : "muted",
    rows: [
      {
        kind: "value",
        id: "summary",
        label: "Status",
        value: status.label,
        tone: nativeTone(status.tone),
      },
      {
        kind: "value",
        id: "base",
        label: "Base distro",
        value: definition.base_distro || "—",
        monospace: true,
      },
      {
        kind: "value",
        id: "packages",
        label: "Packages",
        value: definition.packages.length
          ? definition.packages.join(", ")
          : "None",
        stacked: true,
      },
    ],
  };
}

/** What a runner's build section shows and does. */
export interface BuildView {
  definition: ImageDefinition;
  locked: boolean;
  isAdmin: boolean;
  isInstanceAdmin: boolean;
  /** The action in flight as "<runner id>:<action>". */
  busy: string | null;
  act: (
    runner: Runner,
    build: ListedBuild | undefined,
    id: RunnerBuildActionId,
  ) => void;
  push: (route: string) => void;
}

/** "runner-1", or the start of its id for a runner without a name. */
export function runnerLabel(runner: Runner): string {
  return runner.name || runner.id.slice(0, 8);
}

function latestRows(
  runner: Runner,
  build: ListedBuild | undefined,
): NativeFormRow[] {
  const current = build?.versions.find(
    (version) => version.id === build.current_generation_id,
  );
  if (!current) return [];
  return [
    {
      kind: "value",
      id: `latest-${runner.id}`,
      label: "Latest",
      value: versionName(current),
    },
  ];
}

/**
 * One runner: build status, latest version, actions and versions; only
 * those who manage the build change it (`canManageImageBuild`).
 */
export function buildSection(
  runner: Runner,
  build: ListedBuild | undefined,
  view: BuildView,
): NativeFormSection {
  const online = runner.status === "online";
  const status = getRunnerBuildStatus(build, online);
  const manages = canManageImageBuild(view.definition, runner, view);
  const available = getRunnerBuildActions(build, {
    definitionLocked: view.locked,
  }).filter((action) => manages || action.id === "view_log");
  return {
    id: `runner-${runner.id}`,
    title: `${runnerLabel(runner)}${online ? "" : " · Offline"}`,
    rows: [
      {
        kind: "value",
        id: `status-${runner.id}`,
        label: "Status",
        value: status.label,
        tone: nativeTone(status.tone),
      },
      ...latestRows(runner, build),
      ...available.map(
        (action): NativeFormRow => ({
          kind: "button",
          id: `${runner.id}-${action.id}`,
          testID: `${runner.id}-${action.id}`,
          title: action.label,
          symbol: ACTION_SYMBOLS[action.id],
          destructive: action.kind === "destructive",
          busy: view.busy === `${runner.id}:${action.id}`,
          disabled: Boolean(view.busy),
          onPress: () => {
            view.act(runner, build, action.id);
          },
        }),
      ),
      ...(build?.versions ?? []).map((version) =>
        versionRow(
          version,
          view.definition.name,
          manages && canDeleteVersion(version, !view.locked),
          view.push,
        ),
      ),
    ],
  };
}

/** Deleting (or retrying a failed deletion of) the definition, for admins. */
export function deleteSections(
  definition: ImageDefinition,
  actions: DefinitionActions,
  view: Pick<BuildView, "isAdmin" | "busy" | "push">,
): NativeFormSection[] {
  if (!view.isAdmin || !(actions.canDelete || actions.canRetryDelete))
    return [];
  return [
    {
      id: "danger",
      rows: [
        {
          kind: "button",
          id: "delete",
          testID: "delete-image-definition",
          title: actions.canRetryDelete ? "Retry delete" : "Delete definition",
          symbol: "trash",
          destructive: true,
          disabled: Boolean(view.busy),
          onPress: () => {
            view.push(
              deletionRoute(
                { target_type: "definition", target_id: definition.id },
                definition.name,
              ),
            );
          },
        },
      ],
    },
  ];
}
