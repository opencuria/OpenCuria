/** Image definitions, versions and captured images. */

export type ImageVersionRetention = "latest" | "kept" | "expires_when_unused";

/** Operating system of an image and of the workspaces started from it. */
export type GuestOs = "linux" | "windows";

/** Smallest workspace resources an image supports. */
export interface ImageMinimums {
  vcpus: number;
  memory_mb: number;
  disk_size_gb: number;
}

export interface ImageArtifact {
  id: string;
  source_workspace_id: string | null;
  runner_artifact_id: string;
  name: string;
  size_bytes: number | null;
  status:
    | "creating"
    | "capturing"
    | "building"
    | "ready"
    | "failed"
    | "retired"
    | "pending_deletion"
    | "deleting"
    | "deleted"
    | "delete_failed";
  artifact_kind: "built" | "captured";
  build_job_id?: string | null;
  source_definition_name?: string | null;
  source_runner_id?: string | null;
  is_deactivated?: boolean;
  source_runner_online?: boolean;
  delete_requested_at?: string | null;
  delete_confirmed_at?: string | null;
  delete_last_error?: string;
  created_at: string;
  created_by_id: number | null;
  captured_image_id?: string | null;
  version?: number | null;
  message?: string;
  is_latest?: boolean;
  retention?: ImageVersionRetention | null;
  /** How many workspaces use this version; which ones stays private to their owners. */
  workspace_count?: number;
  /** Missing means Linux. */
  guest_os?: GuestOs;
  /** Guest OS minimums, raised to this version's virtual disk. */
  minimums?: ImageMinimums;
}

/** A versioned captured image with all of its versions (newest first). */
export interface CapturedImage {
  id: string;
  name: string;
  status: "active" | "pending_deletion" | "deleted";
  runner_id: string;
  runner_online: boolean;
  created_by_id: number | null;
  created_at: string;
  latest_id: string | null;
  latest_version: number | null;
  total_size_bytes: number;
  workspace_count: number;
  /** Guest OS of the latest version; missing means Linux. */
  guest_os?: GuestOs;
  /** Minimum resources of the latest version. */
  minimums?: ImageMinimums;
  versions: ImageArtifact[];
}

export interface ImageDefinitionBuildSummary {
  active: number;
  building: number;
  failed: number;
  inactive: number;
  removing: number;
}

export interface ImageDefinition {
  id: string;
  organization_id: string | null;
  created_by_id?: number | null;
  name: string;
  description: string;
  /** A global recipe; only custom definitions can be edited. */
  is_standard: boolean;
  base_distro: string;
  /** Derived from `base_distro`; missing means Linux. */
  guest_os?: GuestOs;
  minimums?: ImageMinimums;
  packages: string[];
  env_vars: Record<string, string>;
  custom_init_script: string;
  is_active: boolean;
  status:
    | "active"
    | "deactivated"
    | "pending_deletion"
    | "deleting"
    | "deleted"
    | "delete_failed";
  runner_build_summary?: ImageDefinitionBuildSummary;
  delete_requested_at?: string | null;
  delete_started_at?: string | null;
  delete_confirmed_at?: string | null;
  delete_last_error?: string;
  delete_attempt_count?: number;
  created_at: string;
  updated_at: string;
}

export interface ImageDefinitionInput {
  name: string;
  description: string;
  base_distro: string;
  packages: string[];
  env_vars: Record<string, string>;
  custom_init_script: string;
}

export interface RunnerImageBuild {
  id: string;
  image_definition_id: string;
  runner_id: string;
  image_artifact_id?: string | null;
  current_generation_id?: string | null;
  pending_generation_id?: string | null;
  status:
    | "pending"
    | "building"
    | "active"
    | "failed"
    | "deactivated"
    | "pending_deletion"
    | "deleting"
    | "deleted"
    | "delete_failed";
  /** Only on create/update responses; list responses carry `build_log_size`. */
  build_log?: string;
  build_log_size?: number;
  build_task_id?: string | null;
  built_at?: string | null;
  deactivated_at?: string | null;
  delete_requested_at?: string | null;
  delete_confirmed_at?: string | null;
  delete_last_error?: string;
  created_at: string;
  updated_at: string;
  versions?: ImageArtifact[];
}
