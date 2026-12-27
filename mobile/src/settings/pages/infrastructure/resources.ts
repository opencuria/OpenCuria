/** Server data shared by the image and runner pages. */
import { useEffect } from "react";
import { visibleImageDefinitions } from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type {
  Runner,
  RunnerSystemMetrics,
} from "@opencuria/client/types/runners";
import { useResource, type ResourceStore } from "../../resources";
import { useSettings } from "../../SettingsContext";
import { usePolling } from "../../usePolling";

const CAPTURED_IMAGES = "captured-images";
const IMAGE_DEFINITIONS = "image-definitions";
const RUNNERS = "runners";

/** Images captured from workspaces, with their versions. */
export function useCapturedImages() {
  const { client, resources } = useSettings();
  return useResource(resources, CAPTURED_IMAGES, () =>
    client.images.listCaptured(),
  );
}

/** The image definitions an admin manages. */
export function useImageDefinitions() {
  const { client, resources } = useSettings();
  return useResource(resources, IMAGE_DEFINITIONS, async () =>
    visibleImageDefinitions(await client.images.listDefinitions()),
  );
}

/** A runner build as listed for its definition, with its versions. */
export type ListedBuild = Awaited<
  ReturnType<OpenCuriaClient["images"]["listRunnerBuilds"]>
>[number];

/** The builds of one definition on every runner. */
export function useRunnerBuilds(definitionId: string) {
  const { client, resources } = useSettings();
  return useResource(resources, runnerBuilds(definitionId), () =>
    client.images.listRunnerBuilds(definitionId),
  );
}

function runnerBuilds(definitionId: string): string {
  return `runner-builds:${definitionId}`;
}

/** After a build changed: its definition and the definition list reload. */
export function invalidateBuilds(
  resources: ResourceStore,
  definitionId: string,
): void {
  resources.invalidate(runnerBuilds(definitionId));
  resources.invalidate(IMAGE_DEFINITIONS);
}

/** The organization's runners and the instance runners. */
export function useRunners() {
  const { client, resources } = useSettings();
  return useResource(resources, RUNNERS, () => client.runners.list());
}

/** Keeps the runners of a page current; the steps of an update show at once. */
export function useLiveRunners({
  data,
  reload,
}: ReturnType<typeof useRunners>): void {
  const { client } = useSettings();
  usePolling(reload, 10000, Boolean(data));
  useEffect(
    () => client.realtime.on("runner:update_changed", () => void reload()),
    [client, reload],
  );
}

/** Puts a runner the server saved in place of its listed copy. */
export function replaceRunner(
  runners: ReturnType<typeof useRunners>,
  saved: Runner,
): void {
  runners.set((current) =>
    (current ?? []).map((entry) => (entry.id === saved.id ? saved : entry)),
  );
}

/** The runners and the one with `runnerId`, once loaded. */
export function useRunner(runnerId: string) {
  const runners = useRunners();
  return {
    runners,
    runner: runners.data?.find((entry) => entry.id === runnerId),
  };
}

/** The latest load sample of one runner. */
export function useRunnerMetrics(runnerId: string) {
  const { client, resources } = useSettings();
  return useResource(resources, `runner-metric:${runnerId}`, () =>
    client.runners.latestMetrics(runnerId),
  );
}

const runnerStorage = (runnerId: string) => `runner-storage:${runnerId}`;

/**
 * What one runner stores: generations, images and workspaces; loads only
 * when `enabled`, for those who manage the runner.
 */
export function useRunnerStorage(runnerId: string, enabled: boolean) {
  const { client, resources } = useSettings();
  return useResource(
    resources,
    runnerStorage(runnerId),
    () => client.runners.storage(runnerId),
    { enabled },
  );
}

/** After an operation changed storage: every runner's storage reloads. */
export function invalidateRunnerStorage(resources: ResourceStore): void {
  resources.invalidate(runnerStorage(""));
}

/**
 * The latest load sample of each runner by id; a runner whose sample cannot
 * load has none.
 */
export function useLatestMetrics(runnerIds: string[]) {
  const { client, resources } = useSettings();
  return useResource(
    resources,
    `runner-metrics:${runnerIds.join(",")}`,
    async () => {
      const entries = await Promise.all(
        runnerIds.map(
          async (id): Promise<[string, RunnerSystemMetrics | null]> => [
            id,
            await client.runners.latestMetrics(id).catch(() => null),
          ],
        ),
      );
      return Object.fromEntries(entries);
    },
    { enabled: runnerIds.length > 0 },
  );
}
