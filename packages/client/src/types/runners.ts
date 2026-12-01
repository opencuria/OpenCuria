/** Runners, their metrics, storage and deletion graph. */

import type { ImageVersionRetention } from "./images";

export interface Runner {
  id: string;
  name: string;
  status: "online" | "offline";
  qemu_min_vcpus: number;
  qemu_max_vcpus: number;
  qemu_default_vcpus: number;
  qemu_min_memory_mb: number;
  qemu_max_memory_mb: number;
  qemu_default_memory_mb: number;
  qemu_min_disk_size_gb: number;
  qemu_max_disk_size_gb: number;
  qemu_default_disk_size_gb: number;
  /** Totals across active workspaces; `null` is unlimited. */
  qemu_max_active_vcpus: number | null;
  qemu_max_active_memory_mb: number | null;
  qemu_max_active_disk_size_gb: number | null;
  organization_id: string;
  connected_at: string | null;
  disconnected_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RunnerCreateInput {
  name: string;
}

/** The API token is returned once and cannot be retrieved again. */
export interface RunnerCreateResult {
  id: string;
  name: string;
  api_token: string;
  /** `install.sh --version` matching the control plane; empty when unknown. */
  control_plane_version: string;
}

export interface RunnerUpdateInput {
  qemu_min_vcpus?: number;
  qemu_max_vcpus?: number;
  qemu_default_vcpus?: number;
  qemu_min_memory_mb?: number;
  qemu_max_memory_mb?: number;
  qemu_default_memory_mb?: number;
  qemu_min_disk_size_gb?: number;
  qemu_max_disk_size_gb?: number;
  qemu_default_disk_size_gb?: number;
  qemu_max_active_vcpus?: number | null;
  qemu_max_active_memory_mb?: number | null;
  qemu_max_active_disk_size_gb?: number | null;
}

export interface RunnerSystemMetrics {
  runner_id: string;
  timestamp: string;
  cpu_usage_percent: number;
  ram_used_bytes: number;
  ram_total_bytes: number;
  disk_used_bytes: number;
  disk_total_bytes: number;
  /** Per-workspace VM usage, keyed by workspace id. */
  vm_metrics?: Record<string, VmSystemMetrics>;
}

export interface VmSystemMetrics {
  cpu_usage_percent: number;
  ram_used_bytes: number;
  ram_total_bytes: number;
  disk_used_bytes: number;
  disk_total_bytes: number;
}

export type DeletionTargetType =
  | "image"
  | "assignment"
  | "definition"
  | "captured_image";

export interface DeletionTarget {
  target_type: DeletionTargetType;
  target_id: string;
}

/** Everything a forced deletion would remove, and what blocks it. */
export interface DeletionGraph {
  fingerprint: string;
  blockers: string[];
  counts: { images: number; workspaces: number };
  images: Array<{
    id: string;
    name: string;
    owner_id: string | null;
    owner_label?: string;
    runner_id: string;
  }>;
  workspaces: Array<{
    id: string;
    /** Only the owner gets the workspace name; it is empty for everyone else. */
    name: string;
    owner_id: string | null;
    owner_label?: string;
    runner_id: string;
  }>;
}

export interface DeletionRequest extends DeletionTarget {
  id: string;
  mode: "deferred" | "force";
  /** e.g. "waiting_dependency", "executing", "reconfirmation_required", "completed". */
  phase: string;
  diagnostic: string;
  can_cancel: boolean;
  approval: DeletionGraph;
  fingerprint: string;
  created_at?: string;
  updated_at?: string;
}

export interface RunnerStorageWorkspace {
  id: string;
  /** Only the owner gets the workspace name; it is empty for everyone else. */
  name: string;
  owner_id: string;
  owner_label: string;
  status: string;
  observed_state: string | null;
  base_image_instance_id: string;
  pending_base_image_instance_id: string | null;
  allocated_bytes: number | null;
  last_activity_at: string;
}

export interface RunnerStorageResource {
  filesystem_id: string | null;
  file_identity: string | null;
  physical_id: string;
  kind: string;
  managed: boolean;
  state: string;
  allocated_bytes: number | null;
  logical_bytes: number | null;
  virtual_bytes: number | null;
  shared_bytes: number | null;
  reclaimable_bytes: number | null;
  aliases: string[];
  dependencies: string[];
  image_id: string | null;
  workspace: RunnerStorageWorkspace | null;
  provenance: string;
}

export interface RunnerStorageRuntime {
  fresh: boolean;
  snapshot_id: number | null;
  collected_at: string | null;
  received_at: string | null;
  filesystems: Array<{
    filesystem_id?: string | null;
    path: string;
    capacity_bytes: number | null;
    used_bytes: number | null;
    available_bytes: number | null;
  }>;
  resources: RunnerStorageResource[];
  diagnostics: {
    complete: boolean;
    errors: string[];
    foreign_resource_count: number;
    collected_at: string;
  } | null;
}

/** One image generation on a runner and the workspaces that depend on it. */
export interface RunnerStorageGeneration {
  id: string;
  name: string;
  owner_label: string;
  definition_id: string | null;
  definition_name: string | null;
  build_job_id: string | null;
  generation: number | null;
  captured_image_id?: string | null;
  line_name?: string | null;
  message?: string;
  is_latest?: boolean;
  retention?: ImageVersionRetention | null;
  status: string;
  assignment_status: string | null;
  runner_ref: string;
  size_bytes: number | null;
  size_source: string;
  origin_type: string;
  revision_id: string | null;
  is_current: boolean;
  is_pending: boolean;
  observed_state: string;
  dependencies: RunnerStorageWorkspace[];
}

export interface RunnerActivity {
  id: string;
  kind: "operation" | "capture" | "recreate" | "deletion";
  title: string;
  target_name: string;
  state: "attention" | "active" | "history";
  outcome: string;
  summary: string;
  diagnostic: string;
  operation_ids: string[];
  created_at: string;
}

export interface RunnerStorage {
  runner_id: string;
  runner_online: boolean;
  latest_snapshot_id: number | null;
  latest_complete: boolean;
  runtimes: RunnerStorageRuntime[];
  generations: RunnerStorageGeneration[];
  activities: RunnerActivity[];
  operations: Array<{
    task_id: string;
    task__status: string;
    task__error: string;
    /** Only set for the viewer's own workspaces. */
    task__workspace__name?: string | null;
    phase: string;
    target: string;
    deliveries: number;
  }>;
  capture_requests: Array<{
    id: string;
    workspace_id: string;
    image_id: string;
    phase: string;
    diagnostic: string;
    resume_suppressed: boolean;
  }>;
}

export type OperationDisposition =
  | "reconcile"
  | "retry"
  | "acknowledge_interrupted";

export interface OperationInspection {
  operation_id: string;
  status: string;
  diagnostic: string;
  review_message?: string;
  phase: string;
  permitted_actions: OperationDisposition[];
  evidence: Record<string, unknown>;
}
