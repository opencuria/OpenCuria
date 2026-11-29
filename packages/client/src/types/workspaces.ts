/** Workspaces, their files and image captures. */

import type { ImageArtifact } from "./images";
import type { WorkspaceWindowsLicense } from "./windowsLicensing";

/** Last observed filesystem usage inside a workspace (`/workspace`). */
export interface WorkspaceDiskUsage {
  used_bytes: number;
  free_bytes: number;
  total_bytes: number;
  observed_at: string;
}

/** The image version a workspace is (or is being) based on. */
export interface ImageVersionRef {
  id: string;
  line_kind: "captured" | "definition" | null;
  line_id: string | null;
  name: string;
  version: number | null;
  message: string;
  status: ImageArtifact["status"];
  latest_id: string | null;
  latest_version: number | null;
  update_available: boolean;
}

/** Workspace as returned by `GET /workspaces/`. */
export interface Workspace {
  id: string;
  name: string;
  status: string;
  runner_id: string;
  active_operation: string | null;
  runner_online: boolean;
  has_active_session: boolean;
  created_at: string;
  updated_at: string;
  intervention_required: boolean;
  lifecycle_diagnostic: string;
  qemu_vcpus: number | null;
  qemu_memory_mb: number | null;
  qemu_disk_size_gb: number | null;
  disk_usage: WorkspaceDiskUsage | null;
  desktop_width: number;
  desktop_height: number;
  last_activity_at: string;
  auto_stop_at: string | null;
  delete_last_error: string;
  credential_ids: string[];
  plugin_ids: string[];
  credentials_present: boolean;
  base_image_name: string | null;
  base_image: ImageVersionRef | null;
  pending_base_image: ImageVersionRef | null;
  repos: string[];
  /** Guest OS of the workspace's image. */
  guest_os: "linux" | "windows";
  /** License state of a Windows workspace; `null` for Linux. */
  windows_license: WorkspaceWindowsLicense | null;
  [key: string]: unknown;
}

export interface WorkspaceCreateInput {
  name: string;
  /** Image artifact to start from; sent as `image_artifact_id`. */
  image_id: string;
  repos?: string[];
  credential_ids?: string[];
  plugin_ids?: string[];
  runner_id?: string | null;
  qemu_vcpus?: number;
  qemu_memory_mb?: number;
  qemu_disk_size_gb?: number;
  desktop_width?: number;
  desktop_height?: number;
}

export interface WorkspaceCreateResult {
  workspace_id: string;
  task_id: string;
  status: string;
  plugin_ids: string[];
}

export interface WorkspaceUpdateInput {
  name?: string;
  credential_ids?: string[];
  plugin_ids?: string[];
  qemu_vcpus?: number;
  qemu_memory_mb?: number;
  qemu_disk_size_gb?: number;
  desktop_width?: number;
  desktop_height?: number;
}

/** PATCH result; credential sync may still be pending on the runner. */
export interface WorkspaceUpdateResult {
  id: string;
  name: string;
  updated_at: string;
  active_operation: string | null;
  credential_ids: string[];
  plugin_ids: string[];
  credentials_present: boolean;
  credential_sync_status: "synced" | "pending" | "failed" | "not_required";
  credential_sync_detail?: string | null;
  qemu_vcpus: number | null;
  qemu_memory_mb: number | null;
  qemu_disk_size_gb: number | null;
  desktop_width: number;
  desktop_height: number;
}

export interface WorkspaceTask {
  id: string;
  workspace_id: string | null;
  type: string;
  status: string;
  error: string;
}

export interface WorkspaceRecreateResult {
  workspace_id: string;
  task_id: string;
  active_operation: string | null;
}

/** Capture as a new image (`name`) or as the next version of `captured_image_id`. */
export interface ImageCaptureInput {
  name?: string;
  captured_image_id?: string | null;
  message?: string;
}

export interface ImageCaptureResult {
  task_id: string;
  workspace_id: string;
}

/** Workspace from the latest version of a captured image; runner and resources come from it. */
export interface CapturedImageWorkspaceInput {
  name?: string;
  credential_ids?: string[];
  plugin_ids?: string[];
}

export interface FileEntry {
  name: string;
  path: string;
  type: "file" | "directory";
  size: number;
  [key: string]: unknown;
}

export interface FileListResult {
  workspace_id: string;
  request_id: string;
  path: string;
  entries: FileEntry[];
  error?: string;
}

export interface FileFindPath {
  /** Full workspace-absolute path returned by the runner (never just a name). */
  path: string;
  name: string;
}

/** Actual runner/backend Socket.IO payload shape. */
export interface FileFindResultEvent {
  workspace_id: string;
  request_id: string;
  query: string;
  paths: Array<FileFindPath | string>;
  truncated: boolean;
  error?: string;
}

/** Public client result; paths are normalized to full workspace-absolute strings. */
export interface FileFindResult extends Omit<FileFindResultEvent, "paths"> {
  paths: string[];
}
