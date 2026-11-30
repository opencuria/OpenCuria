/**
 * Workspace actions the user starts: create, update and rename, the
 * lifecycle actions (stop, resume, remove, recreate) and image captures.
 * Lifecycle actions wait for a running one and leave a pending operation
 * that `transitions` resolves when the workspace reaches its status.
 */

import type { WorkspaceCreateIn, WorkspaceUpdateIn, WorkspaceUpdateOut } from '@/types'
import type { ImageCaptureInput } from '@opencuria/client/types/workspaces'
import { WorkspaceOperation, WorkspaceStatus } from '@/types'
import * as workspacesApi from '@/services/workspaces.api'
import { useImageStore } from '../images'
import { useNotificationStore } from '../notifications'
import type { WorkspaceState } from './state'
import type { WorkspaceTransitions } from './transitions'

export function createActions(
  state: WorkspaceState,
  transitions: WorkspaceTransitions,
  fetchWorkspaces: () => Promise<void>,
) {
  const { workspaces, activeWorkspace, patchWorkspace } = state
  const { isWorkspaceTransitioning, setPendingWorkspaceOperation, getWorkspaceName, captureImage } =
    transitions

  /** True (after telling the user to wait) while another lifecycle action runs. */
  function lifecycleActionRunning(workspaceId: string): boolean {
    if (!isWorkspaceTransitioning(workspaceId)) return false
    useNotificationStore().info(
      'Action already running',
      'Please wait until the current workspace action finishes.',
    )
    return true
  }

  async function createWorkspace(data: WorkspaceCreateIn): Promise<boolean> {
    const notifications = useNotificationStore()
    try {
      const result = await workspacesApi.createWorkspace(data)
      setPendingWorkspaceOperation(result.workspace_id, 'create', WorkspaceStatus.RUNNING)
      notifications.info('Workspace creating', 'Provisioning started. This can take a moment.')
      await fetchWorkspaces()
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to create workspace'
      notifications.error('Creation failed', msg)
      return false
    }
  }

  function applyWorkspaceUpdate(id: string, updated: WorkspaceUpdateOut): void {
    patchWorkspace(id, (workspace) => {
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
    })
  }

  async function updateWorkspace(
    id: string,
    data: WorkspaceUpdateIn,
    opts: { notify?: boolean } = {},
  ): Promise<boolean> {
    const notifications = useNotificationStore()
    if (isWorkspaceTransitioning(id)) return false

    if (data.name !== undefined && !data.name.trim()) {
      if (opts.notify !== false) {
        notifications.error('Update failed', 'Workspace name must not be empty.')
      }
      return false
    }

    try {
      const payload: WorkspaceUpdateIn = {
        ...(data.name !== undefined ? { name: data.name.trim() } : {}),
        ...(data.credential_ids !== undefined ? { credential_ids: data.credential_ids } : {}),
        ...(data.plugin_ids !== undefined ? { plugin_ids: data.plugin_ids } : {}),
        ...(data.qemu_vcpus !== undefined ? { qemu_vcpus: data.qemu_vcpus } : {}),
        ...(data.qemu_memory_mb !== undefined ? { qemu_memory_mb: data.qemu_memory_mb } : {}),
        ...(data.qemu_disk_size_gb !== undefined
          ? { qemu_disk_size_gb: data.qemu_disk_size_gb }
          : {}),
        ...(data.desktop_width !== undefined ? { desktop_width: data.desktop_width } : {}),
        ...(data.desktop_height !== undefined ? { desktop_height: data.desktop_height } : {}),
      }

      const updated = await workspacesApi.updateWorkspace(id, payload)
      applyWorkspaceUpdate(id, updated)
      if (opts.notify !== false) {
        if (
          updated.credential_sync_status === 'pending' ||
          updated.credential_sync_status === 'failed'
        ) {
          notifications.warning(
            'Workspace configuration saved',
            updated.credential_sync_detail ||
              'The workspace configuration was saved, but runner credential synchronization is pending.',
          )
        } else if (updated.active_operation === WorkspaceOperation.RESTARTING) {
          notifications.info(
            'Workspace restarting',
            `${getWorkspaceName(id)} is restarting to apply the new resources.`,
          )
        } else if (data.credential_ids !== undefined) {
          const ws = workspaces.value.find((entry) => entry.id === id) ?? activeWorkspace.value
          if (ws?.status === WorkspaceStatus.RUNNING) {
            notifications.success(
              'Credentials updated',
              'Secrets were applied to the running workspace.',
            )
          } else {
            notifications.success(
              'Workspace updated',
              'Credentials will be applied the next time the workspace starts.',
            )
          }
        } else {
          notifications.success('Workspace updated', 'The workspace settings were saved.')
        }
      }
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to update workspace'
      if (opts.notify !== false) {
        notifications.error('Update failed', msg)
      }
      return false
    }
  }

  async function renameWorkspace(id: string, name: string): Promise<boolean> {
    const trimmed = name.trim()
    if (!trimmed) {
      const notifications = useNotificationStore()
      notifications.error('Rename failed', 'Workspace name must not be empty.')
      return false
    }

    return updateWorkspace(id, { name: trimmed })
  }

  async function stopWorkspace(id: string): Promise<void> {
    const notifications = useNotificationStore()
    if (lifecycleActionRunning(id)) return
    try {
      await workspacesApi.stopWorkspace(id)
      setPendingWorkspaceOperation(id, 'stop', WorkspaceStatus.STOPPED)
      notifications.info('Stopping workspace', `${getWorkspaceName(id)} is stopping…`)
      await fetchWorkspaces()
    } catch (e: unknown) {
      notifications.error('Stop failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  async function resumeWorkspace(id: string): Promise<void> {
    const notifications = useNotificationStore()
    if (lifecycleActionRunning(id)) return
    try {
      await workspacesApi.resumeWorkspace(id)
      setPendingWorkspaceOperation(id, 'start', WorkspaceStatus.RUNNING)
      notifications.info('Starting workspace', `${getWorkspaceName(id)} is starting…`)
      await fetchWorkspaces()
    } catch (e: unknown) {
      notifications.error('Resume failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  async function removeWorkspace(id: string): Promise<void> {
    const notifications = useNotificationStore()
    if (lifecycleActionRunning(id)) return
    try {
      await workspacesApi.deleteWorkspace(id)
      setPendingWorkspaceOperation(id, 'remove', WorkspaceStatus.DELETED)
      const workspace = workspaces.value.find((entry) => entry.id === id) ?? activeWorkspace.value
      if (workspace?.runner_online === false) {
        notifications.info('Removal queued', 'Removal continues when the runner reconnects.')
      } else {
        notifications.info('Removing workspace', `${getWorkspaceName(id)} is being removed…`)
      }
      await fetchWorkspaces()
    } catch (e: unknown) {
      notifications.error('Removal failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  /** Reset to the workspace's own version or update to the latest one. */
  async function recreateWorkspace(id: string, imageId: string): Promise<boolean> {
    const notifications = useNotificationStore()
    if (lifecycleActionRunning(id)) return false
    try {
      const result = await workspacesApi.recreateWorkspace(id, imageId)
      const updating = result.active_operation === WorkspaceOperation.UPDATING
      notifications.info(
        updating ? 'Updating workspace' : 'Resetting workspace',
        `${getWorkspaceName(id)} is being recreated from its image…`,
      )
      await fetchWorkspaces()
      return true
    } catch (e: unknown) {
      notifications.error('Reset failed', e instanceof Error ? e.message : 'Unknown error')
      return false
    }
  }

  async function createImageArtifact(
    workspaceId: string,
    data: ImageCaptureInput,
  ): Promise<boolean> {
    const notifications = useNotificationStore()
    const imageStore = useImageStore()
    try {
      if (
        !(await captureImage(workspaceId, () =>
          workspacesApi.createWorkspaceImageArtifact(workspaceId, data),
        ))
      )
        return false
      await imageStore.fetchCapturedImages()
      notifications.success('Image capturing', 'Image is being captured.')
      return true
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : 'Failed to capture image'
      notifications.error('Image capture failed', msg)
      return false
    }
  }

  return {
    createWorkspace,
    updateWorkspace,
    renameWorkspace,
    stopWorkspace,
    resumeWorkspace,
    removeWorkspace,
    recreateWorkspace,
    createImageArtifact,
  }
}
