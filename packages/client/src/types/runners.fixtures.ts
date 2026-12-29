/**
 * Complete runner REST values for tests;
 * each test overrides what it checks.
 */
import type {
  DeletionGraph,
  DeletionRequest,
  Runner,
  RunnerStorage,
  RunnerStorageGeneration,
  RunnerStorageResource,
  RunnerStorageRuntime,
  RunnerStorageWorkspace,
  RunnerSystemMetrics,
} from "./runners";

type RunnerStorageOperation = RunnerStorage["operations"][number];

const AT = "2026-01-01T00:00:00Z";

/** @internal Test fixture. */
export function buildRunner(overrides: Partial<Runner> = {}): Runner {
  return {
    id: "runner-1",
    name: "Runner",
    status: "online",
    organization_id: "org-1",
    qemu_min_vcpus: 1,
    qemu_max_vcpus: 8,
    qemu_default_vcpus: 2,
    qemu_min_memory_mb: 1024,
    qemu_max_memory_mb: 16384,
    qemu_default_memory_mb: 4096,
    qemu_min_disk_size_gb: 10,
    qemu_max_disk_size_gb: 200,
    qemu_default_disk_size_gb: 20,
    qemu_max_active_vcpus: null,
    qemu_max_active_memory_mb: null,
    qemu_max_active_disk_size_gb: null,
    connected_at: AT,
    disconnected_at: null,
    created_at: AT,
    updated_at: AT,
    version: null,
    update: null,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildRunnerSystemMetrics(
  overrides: Partial<RunnerSystemMetrics> = {},
): RunnerSystemMetrics {
  return {
    runner_id: "runner-1",
    timestamp: AT,
    cpu_usage_percent: 0,
    ram_used_bytes: 0,
    ram_total_bytes: 0,
    disk_used_bytes: 0,
    disk_total_bytes: 0,
    vm_metrics: null,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildStorageGeneration(
  overrides: Partial<RunnerStorageGeneration> = {},
): RunnerStorageGeneration {
  return {
    id: "generation-1",
    name: "Image",
    owner_id: null,
    owner_label: "",
    origin_type: "build",
    status: "active",
    observed_state: "present",
    runner_ref: "",
    size_bytes: null,
    size_source: "",
    generation: null,
    revision_id: null,
    line_name: null,
    message: "",
    retention: null,
    is_current: false,
    is_latest: false,
    is_pending: false,
    assignment_status: null,
    build_job_id: null,
    build_job__current_generation_id: null,
    captured_image_id: null,
    definition_id: null,
    definition_name: null,
    dependencies: [],
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildStorageRuntime(
  overrides: Partial<RunnerStorageRuntime> = {},
): RunnerStorageRuntime {
  return {
    fresh: true,
    snapshot_id: null,
    epoch: null,
    sequence: null,
    collected_at: null,
    received_at: null,
    diagnostics: null,
    filesystems: [],
    resources: [],
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildStorageResource(
  overrides: Partial<RunnerStorageResource> = {},
): RunnerStorageResource {
  return {
    physical_id: "resource-1",
    kind: "disk",
    managed: true,
    state: "unknown",
    allocated_bytes: null,
    logical_bytes: null,
    virtual_bytes: null,
    shared_bytes: null,
    reclaimable_bytes: null,
    aliases: [],
    dependencies: [],
    image_id: null,
    workspace: null,
    provenance: "",
    filesystem_id: null,
    file_identity: null,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildStorageWorkspace(
  overrides: Partial<RunnerStorageWorkspace> = {},
): RunnerStorageWorkspace {
  return {
    id: "workspace-1",
    name: "Workspace",
    owner_id: "user-1",
    owner_label: "",
    status: "stopped",
    last_activity_at: AT,
    base_image_instance_id: "image-instance-1",
    observed_state: null,
    pending_base_image_instance_id: null,
    allocated_bytes: null,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildStorageOperation(
  overrides: Partial<RunnerStorageOperation> = {},
): RunnerStorageOperation {
  return {
    task_id: "operation-1",
    target: "",
    phase: "",
    deliveries: 0,
    task__type: "",
    task__status: "pending",
    task__error: "",
    task__workspace_id: null,
    task__workspace__name: null,
    task__workspace__current_task_id: null,
    heartbeat_at: null,
    deadline_at: AT,
    created_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildDeletionGraph(
  overrides: Partial<DeletionGraph> = {},
): DeletionGraph {
  return {
    fingerprint: "fingerprint",
    blockers: [],
    counts: { images: 0, workspaces: 0 },
    images: [],
    workspaces: [],
    resources: [],
    snapshots: [],
    roots: [],
    edges: [],
    pins: [],
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildDeletionRequest(
  overrides: Partial<DeletionRequest> = {},
): DeletionRequest {
  return {
    id: "deletion-1",
    target_type: "image",
    target_id: "image-1",
    mode: "deferred",
    phase: "requested",
    diagnostic: "",
    can_cancel: true,
    fingerprint: "",
    approval: buildDeletionGraph(),
    children: {},
    released_at: null,
    created_at: AT,
    updated_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildRunnerStorage(
  overrides: Partial<RunnerStorage> = {},
): RunnerStorage {
  return {
    runner_id: "runner-1",
    runner_online: true,
    latest_snapshot_id: null,
    latest_complete: true,
    runtimes: [],
    generations: [],
    operations: [],
    capture_requests: [],
    activities: [],
    ...overrides,
  };
}
