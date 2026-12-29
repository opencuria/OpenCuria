import React from "react";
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
import { route } from "../../routes";
import { MissingItemPage } from "../../MissingItemPage";
import { useSettings, useSettingsNavigation } from "../../SettingsContext";
import { SettingsPage } from "../../SettingsPage";
import { usePageActions, type PageActions } from "../../feedback";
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
function useBuildActions(run: PageActions["run"]) {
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
  run: PageActions["run"],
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
};

/**
 * One image definition: its recipe and, per runner, the build status,
 * lifecycle actions (for those who manage the build), build log and versions.
 */
export function ImageDefinitionPage({
  definitionId,
}: {
  definitionId: string;
}): React.JSX.Element {
  const { isAdmin, isInstanceAdmin } = useSettings();
  const navigation = useSettingsNavigation();
  const definitions = useImageDefinitions();
  const runners = useRunners();
  const builds = useRunnerBuilds(definitionId);
  const definition = definitions.data?.find(
    (entry) => entry.id === definitionId,
  );
  const reload = () =>
    Promise.allSettled([builds.reload(), definitions.reload()]);
  const { busy, run } = usePageActions(reload);
  const act = useBuildActions(run);
  const onMenu = useMenu(definition, run);
  const inFlight =
    definitionNeedsPolling(definition) ||
    (builds.data ?? []).some(buildNeedsPolling);
  usePolling(reload, 3000, inFlight);

  if (!definition)
    return (
      <MissingItemPage
        title="Image definition"
        things="image definition"
        resource={definitions}
        unavailable={UNAVAILABLE}
        testID="settings-image-definition"
      />
    );

  const actions = getDefinitionActions(definition);
  const view: BuildView = {
    definition,
    locked: isDefinitionLocked(definition.status),
    isAdmin,
    isInstanceAdmin,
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
