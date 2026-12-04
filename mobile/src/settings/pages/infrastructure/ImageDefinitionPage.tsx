import React, { useState } from "react";
import {
  buildNeedsPolling,
  definitionNeedsPolling,
  getDefinitionActions,
  isDefinitionLocked,
  type RunnerBuildActionId,
} from "@opencuria/chat-core/imageDefinitionLifecycle";
import type { ImageDefinition } from "@opencuria/client/types/images";
import type { Runner } from "@opencuria/client/types/runners";
import type { NativeFormSection } from "../../../ui/NativeForm.types";
import { showToast } from "../../../ui/toast";
import { errorMessage } from "../../../state/errors";
import { route } from "../../routes";
import { loadFailure } from "../../sections";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePolling } from "../../usePolling";
import { deletionRoute } from "../DeletionPage";
import {
  buildSection,
  definitionMenu,
  deleteSections,
  recipeSection,
  runnerLabel,
  type BuildView,
} from "./definitionSections";
import {
  useImageDefinitions,
  useRunnerBuilds,
  useRunners,
  type ListedBuild,
} from "./resources";

/** Runs one action at a time; the definition and its builds reload afterwards. */
function useRun(reload: () => Promise<unknown>) {
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (
    key: string,
    action: () => Promise<unknown>,
    success: string,
  ) => {
    setBusy(key);
    try {
      await action();
      await reload();
      showToast({ title: success, tone: "success" });
    } catch (cause) {
      showToast({
        title: "The action failed",
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    } finally {
      setBusy(null);
    }
  };
  return { busy, run };
}

/** What a build action needs. */
interface BuildTarget {
  definition: ImageDefinition;
  runner: Runner;
  build: ListedBuild | undefined;
  id: RunnerBuildActionId;
}

/**
 * The build actions of a definition on a runner: building, activating and
 * deactivating run here, rebuilding, the log and removal open their pages.
 */
function useBuildActions(run: ReturnType<typeof useRun>["run"]) {
  const { client } = useSettings();
  const navigation = useSettingsNavigation();
  const build = ({ definition, runner, id }: BuildTarget) => {
    void run(
      `${runner.id}:${id}`,
      () =>
        client.images.createRunnerBuild(definition.id, {
          runner_id: runner.id,
          activate: true,
        }),
      "Build started",
    );
  };
  const toggle = ({ definition, runner, id }: BuildTarget) => {
    if (id !== "activate" && id !== "deactivate") return;
    void run(
      `${runner.id}:${id}`,
      () =>
        client.images.updateRunnerBuild(definition.id, runner.id, {
          action: id,
        }),
      id === "activate" ? "Image activated" : "Image deactivated",
    );
  };
  const remove = ({ definition, runner, build: assignment }: BuildTarget) => {
    if (!assignment) return;
    navigation.push(
      deletionRoute(
        { target_type: "assignment", target_id: assignment.id },
        `${definition.name} on ${runnerLabel(runner)}`,
      ),
    );
  };
  const handlers: Record<RunnerBuildActionId, (target: BuildTarget) => void> = {
    build,
    retry: build,
    activate: toggle,
    deactivate: toggle,
    rebuild: ({ definition, runner }) => {
      navigation.push(
        route("image-definition-rebuild", definition.id, runner.id),
      );
    },
    view_log: ({ definition, runner }) => {
      navigation.push(route("build-log", definition.id, runner.id));
    },
    remove,
    retry_remove: remove,
  };
  return (target: BuildTarget) => {
    handlers[target.id](target);
  };
}

/** The definition menu: edit, duplicate, enable and restore. */
function useMenu(
  definition: ImageDefinition | undefined,
  run: ReturnType<typeof useRun>["run"],
) {
  const { client } = useSettings();
  const navigation = useSettingsNavigation();
  return (id: string) => {
    if (!definition) return;
    if (id === "edit")
      navigation.push(route("image-definition-editor", definition.id));
    else if (id === "duplicate")
      void run(
        "duplicate",
        async () => {
          const copy = await client.images.duplicateDefinition(definition.id);
          navigation.push(route("image-definition", copy.id));
        },
        "Definition duplicated",
      );
    else if (id === "restore" || id === "enable")
      void run(
        id,
        () => client.images.activateDefinition(definition.id),
        id === "enable" ? "Definition enabled" : "Definition restored",
      );
  };
}

const UNAVAILABLE = {
  title: "Definition unavailable",
  description: "This definition no longer exists.",
  symbol: "exclamationmark.triangle",
} as const;

/**
 * One image definition: its recipe and, per runner, the build status,
 * lifecycle actions (admins), build log and versions.
 */
export function ImageDefinitionPage({
  definitionId,
}: {
  definitionId: string;
}): React.JSX.Element {
  const { isAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const definitions = useImageDefinitions();
  const runners = useRunners();
  const builds = useRunnerBuilds(definitionId);
  const definition = definitions.data?.find(
    (entry) => entry.id === definitionId,
  );
  const reload = () =>
    Promise.allSettled([builds.reload(), definitions.reload()]);
  const { busy, run } = useRun(reload);
  const act = useBuildActions(run);
  const onMenu = useMenu(definition, run);
  const inFlight =
    definitionNeedsPolling(definition) ||
    (builds.data ?? []).some(buildNeedsPolling);
  usePolling(reload, 3000, inFlight);

  if (!definition)
    return (
      <SettingsPage
        title="Image definition"
        sections={[]}
        loading={!definitions.data && !definitions.error}
        empty={loadFailure("image definition", definitions) ?? UNAVAILABLE}
        testID="settings-image-definition"
      />
    );

  const actions = getDefinitionActions(definition);
  const view: BuildView = {
    definition,
    locked: isDefinitionLocked(definition.status),
    isAdmin,
    busy,
    act: (runner, build, id) => {
      act({ definition, runner, build, id });
    },
    push: navigation.push,
  };
  const runnerList = runners.data ?? [];
  const menu = definitionMenu(actions, isAdmin);
  const sections: NativeFormSection[] = [
    recipeSection(definition),
    ...runnerList.map((runner) =>
      buildSection(
        runner,
        builds.data?.find((entry) => entry.runner_id === runner.id),
        view,
      ),
    ),
    ...(runnerList.length
      ? []
      : [{ id: "runners-footer", footer: "No runners yet.", rows: [] }]),
    ...deleteSections(definition, actions, view),
  ];

  return (
    <SettingsPage
      title={definition.name}
      sections={sections}
      onRefresh={async () => {
        await Promise.allSettled([
          builds.reload(),
          definitions.reload(),
          runners.reload(),
        ]);
      }}
      actions={menu.length ? menu : undefined}
      onAction={onMenu}
      testID="settings-image-definition"
    />
  );
}
