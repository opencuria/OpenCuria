/** Complete image REST values for tests; each test overrides what it checks. */
import type { components } from "@opencuria/chat-core/generated/openapi";
import type { CapturedImage, ImageDefinition, ImageInstance } from "./images";

type ListedRunnerBuild = components["schemas"]["ImageBuildJobListOut"];
type RunnerBuild = components["schemas"]["ImageBuildJobOut"];

const AT = "2026-01-01T00:00:00Z";
const MINIMUMS = { disk_size_gb: 1, memory_mb: 1, vcpus: 1 };

/** @internal Test fixture. */
export function buildImageInstance(
  overrides: Partial<ImageInstance> = {},
): ImageInstance {
  return {
    id: "instance-1",
    name: "Image",
    kind: "captured",
    status: "active",
    runner_ref: "",
    guest_os: "linux",
    minimums: MINIMUMS,
    version: null,
    generation: null,
    revision_id: null,
    message: "",
    retention: null,
    is_current: false,
    is_latest: false,
    is_deactivated: false,
    size_bytes: null,
    workspace_count: 0,
    build_job_id: null,
    captured_image_id: null,
    source_definition_name: null,
    source_runner_id: null,
    source_runner_online: false,
    source_workspace_id: null,
    delete_confirmed_at: null,
    delete_last_error: "",
    delete_requested_at: null,
    created_by_id: null,
    created_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildCapturedImage(
  overrides: Partial<CapturedImage> = {},
): CapturedImage {
  return {
    id: "captured-1",
    name: "Image",
    status: "active",
    guest_os: "linux",
    minimums: MINIMUMS,
    runner_id: "runner-1",
    runner_online: true,
    latest_id: null,
    latest_version: null,
    versions: [],
    total_size_bytes: 0,
    workspace_count: 0,
    created_by_id: null,
    created_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildImageDefinition(
  overrides: Partial<ImageDefinition> = {},
): ImageDefinition {
  return {
    id: "definition-1",
    organization_id: null,
    name: "Image",
    description: "",
    base_distro: "ubuntu:24.04",
    guest_os: "linux",
    minimums: MINIMUMS,
    packages: [],
    env_vars: {},
    custom_init_script: "",
    status: "active",
    is_active: true,
    is_standard: false,
    runner_build_summary: {
      active: 0,
      building: 0,
      failed: 0,
      inactive: 0,
      removing: 0,
    },
    delete_attempt_count: 0,
    delete_confirmed_at: null,
    delete_last_error: "",
    delete_requested_at: null,
    delete_started_at: null,
    created_by_id: null,
    created_at: AT,
    updated_at: AT,
    ...overrides,
  };
}

const RUNNER_BUILD = {
  id: "build-1",
  image_definition_id: "definition-1",
  runner_id: "runner-1",
  status: "active",
  build_task_id: null,
  image_instance_id: null,
  current_generation_id: null,
  pending_generation_id: null,
  built_at: null,
  deactivated_at: null,
  delete_confirmed_at: null,
  delete_last_error: "",
  delete_requested_at: null,
  created_at: AT,
  updated_at: AT,
};

/** @internal Test fixture: a runner build as listed. */
export function buildListedRunnerBuild(
  overrides: Partial<ListedRunnerBuild> = {},
): ListedRunnerBuild {
  return { ...RUNNER_BUILD, build_log_size: 0, versions: [], ...overrides };
}

/** @internal Test fixture: a created or updated runner build. */
export function buildRunnerBuild(
  overrides: Partial<RunnerBuild> = {},
): RunnerBuild {
  return { ...RUNNER_BUILD, build_log: "", ...overrides };
}
