/** Image definitions, versions and captured images. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

export type ImageInstance = Schemas["ImageInstanceOut"];

/** A versioned captured image with all of its versions (newest first). */
export type CapturedImage = Schemas["CapturedImageOut"];

export type ImageDefinition = Schemas["ImageDefinitionOut"];

export type ImageDefinitionInput = Schemas["ImageDefinitionCreateIn"];

export type RunnerBuildCreateInput = Schemas["ImageBuildJobCreateIn"];

export type RunnerBuildUpdateInput = Schemas["ImageBuildJobUpdateIn"];

/** A runner build as listed (with `build_log_size`) or created/updated. */
export type RunnerImageBuild =
  | Schemas["ImageBuildJobListOut"]
  | Schemas["ImageBuildJobOut"];
