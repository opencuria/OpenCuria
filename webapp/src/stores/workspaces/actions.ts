/**
 * Workspace actions the user starts: create, update and rename, the
 * lifecycle actions (stop, resume, remove, recreate) and image captures.
 * Lifecycle actions wait for a running one and leave a pending operation
 * that `transitions` resolves when the workspace reaches its status.
 */

import type {
  WorkspaceCreateInput,
  WorkspaceStatus,
  WorkspaceUpdateInput,
  WorkspaceUpdateResult,
} from '@opencuria/client/types/workspaces'
import type { ImageCaptureInput } from '@opencuria/client/types/workspaces'
import { nonEmpty } from '@opencuria/chat-core/text'
import * as workspacesApi from '@/services/workspaces.api'
import { errorMessage } from '@opencuria/client/failures'
import { useImageStore } from '../images'
import { useNotificationStore } from '../notifications'
import type { PendingWorkspaceOperationType, WorkspaceState } from './state'
import type { WorkspaceTransitions } from './transitions'

/** The fields of an update the server takes; the name is trimmed. */
function updatePayload(data: WorkspaceUpdateInput): WorkspaceUpdateInput {
  return {
    ...(data.name != null ? { name: data.name.trim() } : {}),
    ...(data.credential_ids !== undefined ? { credential_ids: data.credential_ids } : {}),
    ...(data.plugin_ids !== undefined ? { plugin_ids: data.plugin_ids } : {}),
    ...(data.qemu_vcpus !== undefined ? { qemu_vcpus: data.qemu_vcpus } : {}),
    ...(data.qemu_memory_mb !== undefined ? { qemu_memory_mb: data.qemu_memory_mb } : {}),
    ...(data.qemu_disk_size_gb !== undefined ? { qemu_disk_size_gb: data.qemu_disk_size_gb } : {}),
    ...(data.desktop_width !== undefined ? { desktop_width: data.desktop_width } : {}),
    ...(data.desktop_height !== undefined ? { desktop_height: data.desktop_height } : {}),
    ...(data.sharing != null ? { sharing: data.sharing } : {}),
  }
}

/** Whether an update names another credential set than the workspace has, in any order. */
function credentialsDiffer(
  next: readonly string[] | null | undefined,
  current: readonly string[] | undefined,
): boolean {
  if (next == null) return false
  const known = new Set(current)
  return next.length !== known.size || next.some((id) => !known.has(id))
}

interface Notice {
  kind: 'success' | 'info' | 'warning'
  title: string
  detail: string
}

/** What saving an update tells the user, by what the server reports back. */
function updateNotice(
  updated: WorkspaceUpdateResult,
  context: { credentialsChanged: boolean; running: boolean; workspaceName: string },
): Notice {
  if (updated.credential_sync_status === 'pending' || updated.credential_sync_status === 'failed') {
    return {
      kind: 'warning',
      title: 'Workspace configuration saved',
      detail:
        nonEmpty(updated.credential_sync_detail) ??
        'The workspace configuration was saved, but runner credential synchronization is pending.',
    }
  }
  if (updated.active_operation === 'restarting') {
    return {
      kind: 'info',
      title: 'Workspace restarting',
      detail: `${context.workspaceName} is restarting to apply the new resources.`,
    }
  }
  if (!context.credentialsChanged) {
    return {
      kind: 'success',
      title: 'Workspace updated',
      detail: 'The workspace settings were saved.',
    }
  }
  return context.running
    ? {
        kind: 'success',
        title: 'Credentials updated',
        detail: 'Secrets were applied to the running workspace.',
      }
    : {
        kind: 'success',
        title: 'Workspace updated',
        detail: 'Credentials will be applied the next time the workspace starts.',
      }
}

function applyWorkspaceUpdate(
  state: WorkspaceState,
  id: string,
  updated: WorkspaceUpdateResult,
): void {
  state.patchWorkspace(id, (workspace) => {
    workspace.name = updated.name
    workspace.updated_at = updated.updated_at
    workspace.active_operation = updated.active_operation
    workspace.credential_ids = updated.credential_ids
    workspace.plugin_ids = updated.plugin_ids
    workspace.credentials_present = updated.credentials_present
    workspace.qemu_vcpus = updated.qemu_vcpus
    workspace.qemu_memory_mb = updated.qemu_memory_mb
    workspace.qemu_disk_size_gb = updated.qemu_disk_size_gb
    workspace.desktop_width = updated.desktop_width
    workspace.desktop_height = updated.desktop_height
    workspace.sharing = updated.sharing
  })
}

/** One lifecycle action: its request, the operation it leaves pending and its notices. */
interface LifecycleAction<T> {
  request: () => Promise<T>
  pending?: { operation: PendingWorkspaceOperationType; expectedStatus: WorkspaceStatus }
  started: (result: T) => { title: string; detail: string }
  failure: string
}

/** Create, update and rename. */
function createEdits(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  fetchWorkspaces: () => Promise<void>,
) {
  const { workspaces, activeWorkspace } = state

  async function createWorkspace(data: WorkspaceCreateInput): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      const result = await workspacesApi.createWorkspace(data)
      transitions.setPendingWorkspaceOperation(result.workspace_id, 'create', 'running')
      notifications.info('Workspace creating', 'Provisioning started. This can take a moment.')
      await fetchWorkspaces()
      return true
    } catch (e: unknown) {
      notifications.error('Creation failed', errorMessage(e, 'Failed to create workspace'))
      return false
    }
  }

  function findWorkspace(id: string) {
    return workspaces.value.find((entry) => entry.id === id) ?? activeWorkspace.value
  }

  /** The notice's view of the workspace once the update is applied (its new name included). */
  function noticeContext(id: string, credentialsChanged: boolean) {
    return {
      credentialsChanged,
      running: findWorkspace(id)?.status === 'running',
      workspaceName: transitions.getWorkspaceName(id),
    }
  }

  async function updateWorkspace(
    id: string,
    data: WorkspaceUpdateInput,
    opts: { notify?: boolean } = {},
  ): Promise<boolean> {
    const notifications = useNotificationStore()
    if (transitions.isWorkspaceTransitioning(id)) return false
    const notify = opts.notify !== false
    if (data.name != null && !data.name.trim()) {
      if (notify) notifications.error('Update failed', 'Workspace name must not be empty.')
      return false
    }
    // Settings forms always send the whole set; only another set is news. Read
    // it before the update replaces the workspace's set.
    const credentialsChanged = credentialsDiffer(
      data.credential_ids,
      findWorkspace(id)?.credential_ids,
    )
    try {
      const updated = await workspacesApi.updateWorkspace(id, updatePayload(data))
      applyWorkspaceUpdate(state, id, updated)
      if (!notify) return true
      const { kind, title, detail } = updateNotice(updated, noticeContext(id, credentialsChanged))
      notifications[kind](title, detail)
      return true
    } catch (e: unknown) {
      if (notify)
        notifications.error('Update failed', errorMessage(e, 'Failed to update workspace'))
      return false
    }
  }

  async function renameWorkspace(id: string, name: string): Promise<boolean> {
    const trimmed = name.trim()
    if (!trimmed) {
      useNotificationStore().error('Rename failed', 'Workspace name must not be empty.')
      return false
    }
    return updateWorkspace(id, { name: trimmed })
  }

  return { createWorkspace, updateWorkspace, renameWorkspace }
}

/** Stop, resume, remove and recreate, one at a time per workspace. */
function createLifecycle(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  fetchWorkspaces: () => Promise<void>,
) {
  const { workspaces, activeWorkspace } = state
  const name = (id: string) => transitions.getWorkspaceName(id)

  /** True (after telling the user to wait) while another lifecycle action runs. */
  function lifecycleActionRunning(workspaceId: string): boolean {
    if (!transitions.isWorkspaceTransitioning(workspaceId)) return false
    useNotificationStore().info(
      'Action already running',
      'Please wait until the current workspace action finishes.',
    )
    return true
  }

  async function runLifecycleAction<T>(id: string, action: LifecycleAction<T>): Promise<boolean> {
    const notifications = useNotificationStore()
    if (lifecycleActionRunning(id)) return false
    try {
      const result = await action.request()
      if (action.pending) {
        const { operation, expectedStatus } = action.pending
        transitions.setPendingWorkspaceOperation(id, operation, expectedStatus)
      }
      const { title, detail } = action.started(result)
      notifications.info(title, detail)
      await fetchWorkspaces()
      return true
    } catch (e: unknown) {
      notifications.error(action.failure, errorMessage(e))
      return false
    }
  }

  async function stopWorkspace(id: string): Promise<void> {
    await runLifecycleAction(id, {
      request: () => workspacesApi.stopWorkspace(id),
      pending: { operation: 'stop', expectedStatus: 'stopped' },
      started: () => ({ title: 'Stopping workspace', detail: `${name(id)} is stopping…` }),
      failure: 'Stop failed',
    })
  }

  async function resumeWorkspace(id: string): Promise<void> {
    await runLifecycleAction(id, {
      request: () => workspacesApi.resumeWorkspace(id),
      pending: { operation: 'start', expectedStatus: 'running' },
      started: () => ({ title: 'Starting workspace', detail: `${name(id)} is starting…` }),
      failure: 'Resume failed',
    })
  }

  async function removeWorkspace(id: string): Promise<void> {
    await runLifecycleAction(id, {
      request: () => workspacesApi.deleteWorkspace(id),
      pending: { operation: 'remove', expectedStatus: 'deleted' },
      started: () => {
        const workspace = workspaces.value.find((entry) => entry.id === id) ?? activeWorkspace.value
        return workspace?.runner_online === false
          ? { title: 'Removal queued', detail: 'Removal continues when the runner reconnects.' }
          : { title: 'Removing workspace', detail: `${name(id)} is being removed…` }
      },
      failure: 'Removal failed',
    })
  }

  /** Reset to the workspace's own version or update to the latest one. */
  function recreateWorkspace(id: string, imageId: string): Promise<boolean> {
    return runLifecycleAction(id, {
      request: () => workspacesApi.recreateWorkspace(id, imageId),
      started: (result) => ({
        title:
          result.active_operation === 'updating' ? 'Updating workspace' : 'Resetting workspace',
        detail: `${name(id)} is being recreated from its image…`,
      }),
      failure: 'Reset failed',
    })
  }

  return { stopWorkspace, resumeWorkspace, removeWorkspace, recreateWorkspace }
}

export function createActions(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  fetchWorkspaces: () => Promise<void>,
) {
  async function createImageInstance(
    workspaceId: string,
    data: ImageCaptureInput,
  ): Promise<boolean> {
    const notifications = useNotificationStore()
    const imageStore = useImageStore()
    try {
      const captured = await transitions.captureImage(workspaceId, () =>
        workspacesApi.createWorkspaceImageInstance(workspaceId, data),
      )
      if (!captured) return false
      await imageStore.fetchCapturedImages()
      notifications.success('Image capturing', 'Image is being captured.')
      return true
    } catch (e: unknown) {
      notifications.error('Image capture failed', errorMessage(e, 'Failed to capture image'))
      return false
    }
  }

  return {
    ...createEdits(state, transitions, fetchWorkspaces),
    ...createLifecycle(state, transitions, fetchWorkspaces),
    createImageInstance,
  }
}
