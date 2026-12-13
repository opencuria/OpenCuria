import React from "react";
import { renderFrom, withArgument, withPair } from "../../routes";
import { BuildLogPage } from "./BuildLogPage";
import {
  CapturedImagePage,
  RenameCapturedImagePage,
} from "./CapturedImagePage";
import { CapturedImagesPage } from "./CapturedImagesPage";
import { ImageDefinitionEditorPage } from "./ImageDefinitionEditorPage";
import { ImageDefinitionPage } from "./ImageDefinitionPage";
import { ImageDefinitionsPage } from "./ImageDefinitionsPage";
import { NewRunnerPage, RunnerTokenPage } from "./NewRunnerPage";
import { RebuildPage } from "./RebuildPage";
import { RunnerLimitsPage } from "./RunnerLimitsPage";
import { RunnerOperationPage } from "./RunnerOperationPage";
import { RunnerPage } from "./RunnerPage";
import { RunnersPage } from "./RunnersPage";

const INFRASTRUCTURE_PAGES = {
  "captured-images": () => <CapturedImagesPage />,
  "captured-image": withArgument((id) => <CapturedImagePage imageId={id} />),
  "captured-image-rename": withArgument((id) => (
    <RenameCapturedImagePage imageId={id} />
  )),
  "image-definitions": () => <ImageDefinitionsPage />,
  "image-definition": withArgument((id) => (
    <ImageDefinitionPage definitionId={id} />
  )),
  "image-definition-editor": withArgument((id) => (
    <ImageDefinitionEditorPage definitionId={id === "new" ? null : id} />
  )),
  "image-definition-rebuild": withPair((definitionId, runnerId) => (
    <RebuildPage definitionId={definitionId} runnerId={runnerId} />
  )),
  "build-log": withPair((definitionId, runnerId) => (
    <BuildLogPage definitionId={definitionId} runnerId={runnerId} />
  )),
  runners: () => <RunnersPage />,
  runner: withArgument((id) => <RunnerPage runnerId={id} />),
  "runner-new": () => <NewRunnerPage />,
  "runner-token": withArgument((id) => <RunnerTokenPage runnerId={id} />),
  "runner-limits": withArgument((id) => <RunnerLimitsPage runnerId={id} />),
  "runner-operation": withArgument((id) => (
    <RunnerOperationPage operationId={id} />
  )),
};

/**
 * Pages for Captured images, Image definitions and Runners.
 * Returns `undefined` for routes this group does not own.
 */
export function renderInfrastructureRoute(
  page: string,
  argument: string,
): React.ReactNode {
  return renderFrom(INFRASTRUCTURE_PAGES, page, argument);
}
