import React, { useState } from "react";
import { Alert } from "react-native";
import type { Runner, RunnerStorage } from "@opencuria/client/types/runners";
import type {
  NativeFormRow,
  NativeFormSection,
} from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import { MissingItemPage } from "../../MissingItemPage";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { showFailure, usePageActions, type PageActions } from "../../feedback";
import { usePolling } from "../../usePolling";
import {
  replaceRunner,
  useLiveRunners,
  useRunner,
  useRunnerMetrics,
  useRunnerStorage,
} from "./resources";
import {
  activitySections,
  imageSections,
  inventorySection,
  resourceSections,
  scanFinished,
  type InventoryState,
  type RunnerHandlers,
} from "./runnerSections";
import {
  canManageRunner,
  isInstanceRunner,
} from "@opencuria/chat-core/runnerAccess";
import { softwareSections, useRunnerSoftware } from "./runnerSoftware";
import { runnerConnection } from "./runners";

/**
 * The runner page's actions: one at a time, the storage reloading after
 * each; an inventory scan counts as queued until a newer complete inventory
 * arrives.
 */
function useRunnerActions(runnerId: string, manages: boolean) {
  const { client } = useSettings();
  const storage = useRunnerStorage(runnerId, manages);
  const [scan, setScan] = useState<string | null>(null);
  const { busy, track, run } = usePageActions(storage.reload);
  const refresh = () =>
    track("scan", async () => {
      try {
        const { requested_at } = await client.runners.refreshStorage(runnerId);
        setScan(requested_at);
      } catch (cause) {
        showFailure(
          "Inventory refresh refused",
          cause,
          "The runner must be online.",
        );
      }
    });
  const scanning = scan !== null && !scanFinished(storage.data, scan);
  return { storage, busy, track, run, refresh, scanning };
}

/**
 * Connection, whom an instance runner serves, and the QEMU limits page for
 * those who manage the runner.
 */
function runnerSection(runner: Runner, manages: boolean): NativeFormSection {
  const rows: NativeFormRow[] = [
    {
      kind: "value",
      id: "connection",
      label: "Connection",
      value: runnerConnection(runner),
      tone: runner.status === "online" ? "success" : "muted",
    },
  ];
  if (isInstanceRunner(runner))
    rows.push({
      kind: "value",
      id: "serves",
      label: "Serves",
      value: "All organizations",
    });
  if (manages)
    rows.push({
      kind: "link",
      id: "limits",
      title: "QEMU limits",
      symbol: "slider.horizontal.3",
      route: route("runner-limits", runner.id),
    });
  return { id: "runner", rows };
}

/** Inventory, activities and images of a runner the user manages. */
function managedSections(
  inventory: InventoryState,
  storage: RunnerStorage | undefined,
  handlers: RunnerHandlers,
): NativeFormSection[] {
  return [
    inventorySection(inventory),
    ...activitySections(storage?.activities ?? [], handlers),
    ...imageSections(storage?.generations ?? [], handlers),
  ];
}

/**
 * Hands the runner to the instance or to the active organization after
 * asking; the server refuses while other organizations still use it.
 */
function useScopeChange(
  runners: ReturnType<typeof useRunner>["runners"],
  run: PageActions["run"],
) {
  const { client, organization } = useSettings();
  const name = organization?.name ?? "this organization";
  const move = (runner: Runner, instance: boolean) =>
    run(
      "scope",
      async () => {
        replaceRunner(
          runners,
          await client.runners.update(runner.id, { instance }),
        );
      },
      instance
        ? "Runner shared with all organizations"
        : `Runner moved to ${name}`,
    );
  return (runner: Runner) => {
    const instance = !isInstanceRunner(runner);
    Alert.alert(
      instance ? "Share with all organizations?" : `Move to ${name}?`,
      instance
        ? "Every organization can then run workspaces on this runner, and only instance admins manage it."
        : `Only ${name} can then use this runner, and its admins manage it.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: instance ? "Share" : "Move",
          onPress: () => void move(runner, instance),
        },
      ],
    );
  };
}

/** Sharing an organization's runner with all organizations, or moving it back. */
function scopeSection(
  runner: Runner,
  busy: string | null,
  onPress: () => void,
): NativeFormSection {
  const shared = isInstanceRunner(runner);
  return {
    id: "scope",
    rows: [
      {
        kind: "button",
        id: "scope",
        testID: "runner-scope",
        title: shared
          ? "Move to this organization"
          : "Share with all organizations",
        symbol: shared ? "building.2" : "globe",
        busy: busy === "scope",
        disabled: Boolean(busy),
        onPress,
      },
    ],
  };
}

/** What the rows of a loaded runner's page do. */
function useHandlers(
  runner: Runner | undefined,
  run: ReturnType<typeof useRunnerActions>["run"],
): RunnerHandlers | null {
  const { client, workspaces, onOpenWorkspace } = useSettings();
  const navigation = useSettingsNavigation();
  if (!runner) return null;
  return {
    runner,
    workspaces,
    push: navigation.push,
    openWorkspace: onOpenWorkspace,
    cancelDeletion: (activity) => {
      void run(
        `cancel:${activity.id}`,
        () => client.deletions.cancel(activity.id),
        "Deletion request cancelled",
      );
    },
    rebuild: (generation, definitionId) => {
      void run(
        `rebuild:${generation.id}`,
        () =>
          client.images.updateRunnerBuild(definitionId, runner.id, {
            action: "rebuild",
          }),
        "Build started",
      );
    },
  };
}

/**
 * One runner (admins): connection and load; for those who manage it also its
 * software and the updates of it, QEMU limits, the storage inventory with its
 * images and activities that need attention. Instance admins share it with all
 * organizations or move it to this one.
 */
export function RunnerPage({
  runnerId,
}: {
  runnerId: string;
}): React.JSX.Element {
  const settings = useSettings();
  const listed = useRunner(runnerId);
  const { runners, runner } = listed;
  useLiveRunners(runners);
  const manages = runner !== undefined && canManageRunner(runner, settings);
  const metrics = useRunnerMetrics(runnerId);
  const { storage, busy, track, run, refresh, scanning } = useRunnerActions(
    runnerId,
    manages,
  );
  const software = useRunnerSoftware(runnerId, listed, { busy, track });
  const handlers = useHandlers(runner, run);
  const changeScope = useScopeChange(runners, run);
  usePolling(storage.reload, 10000, manages);
  usePolling(metrics.reload, 60000);

  if (!runner || !handlers)
    return (
      <MissingItemPage
        title="Runner"
        things="runner"
        resource={runners}
        unavailable={{
          title: "Runner unavailable",
          description: "This runner no longer exists.",
        }}
        testID="settings-runner"
      />
    );

  // Handing a runner over takes both roles: the server checks the runner's
  // current and its new owner.
  const moves = settings.isAdmin && settings.isInstanceAdmin;
  const inventory: InventoryState = {
    storage,
    scanning,
    busy,
    online: runner.status === "online",
    refresh: () => void refresh(),
  };
  const sections: NativeFormSection[] = [
    runnerSection(runner, manages),
    ...softwareSections(runner, software),
    ...resourceSections(metrics.data),
    ...(manages ? managedSections(inventory, storage.data, handlers) : []),
    ...(moves
      ? [
          scopeSection(runner, busy, () => {
            changeScope(runner);
          }),
        ]
      : []),
  ];

  return (
    <SettingsPage
      title={runner.name || runner.id.slice(0, 8)}
      sections={sections}
      onRefresh={async () => {
        await Promise.allSettled([
          ...(manages ? [storage.reload()] : []),
          metrics.reload(),
          runners.reload(),
        ]);
      }}
      testID="settings-runner"
    />
  );
}
