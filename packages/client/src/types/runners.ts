/** Runners, their metrics, storage and deletion graph. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

export type Runner = Schemas["RunnerOut"];

export type RunnerStatus = Schemas["RunnerStatus"];

export type RunnerCreateInput = Schemas["RunnerCreateIn"];

/** The API token is returned once and cannot be retrieved again. */
export type RunnerCreateResult = Schemas["RunnerCreateOut"];

export type RunnerUpdateInput = Schemas["RunnerUpdateIn"];

export type RunnerSystemMetrics = Schemas["RunnerSystemMetricsOut"];

export type VmSystemMetrics = Schemas["VmMetricsOut"];

export type DeletionTarget = Pick<
  Schemas["DeletionRequestOut"],
  "target_type" | "target_id"
>;

export type DeletionMode = Schemas["DeletionRequestOut"]["mode"];

/** Everything a forced deletion would remove, and what blocks it. */
export type DeletionGraph = Schemas["DeletionGraphOut"];

export type DeletionRequest = Schemas["DeletionRequestOut"];

export type RunnerStorageWorkspace = Schemas["StorageWorkspaceOut"];

export type RunnerStorageResource = Schemas["StorageResourceOut"];

export type RunnerStorageRuntime = Schemas["StorageRuntimeOut"];

/** One image generation on a runner and the workspaces that depend on it. */
export type RunnerStorageGeneration = Schemas["StorageGenerationOut"];

export type RunnerActivity = Schemas["RunnerActivityOut"];

export type RunnerStorage = Schemas["RunnerStorageOut"];

export type OperationInspection = Schemas["OperationSummaryOut"];

export type OperationDisposition =
  OperationInspection["permitted_actions"][number];
