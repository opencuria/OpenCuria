import { routed } from "../../routeElement.fixtures";
import { BuildLogPage } from "./BuildLogPage";
import {
  CapturedImagePage,
  RenameCapturedImagePage,
} from "./CapturedImagePage";
import { CapturedImagesPage } from "./CapturedImagesPage";
import { ImageDefinitionEditorPage } from "./ImageDefinitionEditorPage";
import { ImageDefinitionPage } from "./ImageDefinitionPage";
import { ImageDefinitionsPage } from "./ImageDefinitionsPage";
import { renderInfrastructureRoute } from "./index";
import { NewRunnerPage, RunnerTokenPage } from "./NewRunnerPage";
import { RebuildPage } from "./RebuildPage";
import { RunnerLimitsPage } from "./RunnerLimitsPage";
import { RunnerOperationPage } from "./RunnerOperationPage";
import { RunnerPage } from "./RunnerPage";
import { RunnersPage } from "./RunnersPage";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

describe("renderInfrastructureRoute", () => {
  it.each([
    ["captured-images", "", CapturedImagesPage, {}],
    ["captured-image", "i1", CapturedImagePage, { imageId: "i1" }],
    ["captured-image-rename", "i1", RenameCapturedImagePage, { imageId: "i1" }],
    ["image-definitions", "", ImageDefinitionsPage, {}],
    ["image-definition", "d1", ImageDefinitionPage, { definitionId: "d1" }],
    [
      "image-definition-editor",
      "d1",
      ImageDefinitionEditorPage,
      { definitionId: "d1" },
    ],
    [
      "image-definition-editor",
      "new",
      ImageDefinitionEditorPage,
      { definitionId: null },
    ],
    [
      "image-definition-rebuild",
      "d1:r1",
      RebuildPage,
      { definitionId: "d1", runnerId: "r1" },
    ],
    [
      "build-log",
      "d1:r1",
      BuildLogPage,
      { definitionId: "d1", runnerId: "r1" },
    ],
    ["runners", "", RunnersPage, {}],
    ["runner", "r1", RunnerPage, { runnerId: "r1" }],
    ["runner-new", "", NewRunnerPage, {}],
    ["runner-token", "r1", RunnerTokenPage, { runnerId: "r1" }],
    ["runner-limits", "r1", RunnerLimitsPage, { runnerId: "r1" }],
    ["runner-operation", "o1", RunnerOperationPage, { operationId: "o1" }],
  ])("routes %s %s", (page, argument, type, props) => {
    expect(routed(renderInfrastructureRoute(page, argument))).toEqual({
      type,
      props,
    });
  });

  it("needs the arguments a page names", () => {
    expect(routed(renderInfrastructureRoute("runner", ""))).toBeNull();
    expect(routed(renderInfrastructureRoute("build-log", "d1"))).toBeNull();
    expect(routed(renderInfrastructureRoute("providers", ""))).toBeNull();
  });
});
