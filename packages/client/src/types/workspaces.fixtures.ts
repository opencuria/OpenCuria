/**
 * Complete workspace REST values for tests;
 * each test overrides what it checks.
 */
import type {
  ImageVersionRef,
  Workspace,
  WorkspaceUpdateResult,
} from "./workspaces";

const AT = "2026-01-01T00:00:00Z";

/** @internal Test fixture. */
export function buildWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return {
    id: "workspace-1",
    name: "Workspace",
    status: "running",
    active_operation: null,
    runner_id: "runner-1",
    runner_online: true,
    guest_os: "linux",
    qemu_vcpus: 2,
    qemu_memory_mb: 4096,
    qemu_disk_size_gb: 20,
    desktop_width: 1920,
    desktop_height: 1080,
    repos: [],
    credential_ids: [],
    credentials_present: false,
    plugin_ids: [],
    has_active_session: false,
    intervention_required: false,
    lifecycle_diagnostic: "",
    base_image: null,
    base_image_name: null,
    pending_base_image: null,
    disk_usage: null,
    windows_license: null,
    auto_stop_at: null,
    auto_stop_timeout_minutes: null,
    delete_attempt_count: 0,
    delete_confirmed_at: null,
    delete_last_error: "",
    delete_requested_at: null,
    delete_started_at: null,
    created_by_id: 1,
    sharing: "private",
    access: "owner",
    owner_label: "Ada Lovelace",
    created_at: AT,
    updated_at: AT,
    last_activity_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildWorkspaceUpdateResult(
  overrides: Partial<WorkspaceUpdateResult> = {},
): WorkspaceUpdateResult {
  return {
    id: "workspace-1",
    name: "Workspace",
    active_operation: null,
    qemu_vcpus: 2,
    qemu_memory_mb: 4096,
    qemu_disk_size_gb: 20,
    desktop_width: 1920,
    desktop_height: 1080,
    credential_ids: [],
    plugin_ids: [],
    credentials_present: false,
    credential_sync_status: "not_required",
    credential_sync_detail: null,
    intervention_required: false,
    lifecycle_diagnostic: "",
    sharing: "private",
    updated_at: AT,
    ...overrides,
  };
}

/** @internal Test fixture. */
export function buildImageVersionRef(
  overrides: Partial<ImageVersionRef> = {},
): ImageVersionRef {
  return {
    id: "v1",
    line_kind: "captured",
    line_id: "line",
    name: "Node dev",
    version: 1,
    message: "",
    status: "ready",
    latest_id: "v1",
    latest_version: 1,
    update_available: false,
    ...overrides,
  };
}
