import React, { useState } from "react";
import type { Runner } from "@opencuria/client/types/runners";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { route } from "../../routes";
import { MissingItemPage } from "../../MissingItemPage";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { showFailure, usePageActions } from "../../feedback";
import { usePolling } from "../../usePolling";
import { useRunner, useRunnerMetrics, useRunnerStorage } from "./resources";
import {
  activitySections,
  imageSections,
  inventorySection,
  resourceSections,
  scanFinished,
  type RunnerHandlers,
} from "./runnerSections";
import { runnerConnection } from "./runners";

/**
 * The runner page's actions: one at a time, the storage reloading after
 * each; an inventory scan counts as queued until a newer complete inventory
 * arrives.
 */
function useRunnerActions(runnerId: string) {
  const { client } = useSettings();
  const storage = useRunnerStorage(runnerId);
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
  return { storage, busy, run, refresh, scanning };
}

/** Connection and the QEMU limits page. */
function runnerSection(runner: Runner): NativeFormSection {
  return {
    id: "runner",
    rows: [
      {
        kind: "value",
        id: "connection",
        label: "Connection",
        value: runnerConnection(runner),
        tone: runner.status === "online" ? "success" : "muted",
      },
      {
        kind: "link",
        id: "limits",
        title: "QEMU limits",
        symbol: "slider.horizontal.3",
        route: route("runner-limits", runner.id),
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
 * One runner (admins): connection and load, QEMU limits, the storage
 * inventory with its images, and activities that need attention.
 */
export function RunnerPage({
  runnerId,
}: {
  runnerId: string;
}): React.JSX.Element {
  const { runners, runner } = useRunner(runnerId);
  const metrics = useRunnerMetrics(runnerId);
  const { storage, busy, run, refresh, scanning } = useRunnerActions(runnerId);
  const handlers = useHandlers(runner, run);
  usePolling(storage.reload, 10000);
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

  const sections: NativeFormSection[] = [
    runnerSection(runner),
    ...resourceSections(metrics.data),
    inventorySection({
      storage,
      scanning,
      busy,
      online: runner.status === "online",
      refresh: () => void refresh(),
    }),
    ...activitySections(storage.data?.activities ?? [], handlers),
    ...imageSections(storage.data?.generations ?? [], handlers),
  ];

  return (
    <SettingsPage
      title={runner.name || runner.id.slice(0, 8)}
      sections={sections}
      onRefresh={async () => {
        await Promise.allSettled([
          storage.reload(),
          metrics.reload(),
          runners.reload(),
        ]);
      }}
      testID="settings-runner"
    />
  );
}
