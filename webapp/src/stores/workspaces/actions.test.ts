import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ApiRequestError } from '@opencuria/client/api'
import { buildWorkspaceUpdateResult } from '@opencuria/client/types/workspaces.fixtures'
import { toast } from 'vue-sonner'

import * as workspacesApi from '@/services/workspaces.api'
import { useWorkspaceStore } from '@/stores/workspaces'
import { makeWorkspace } from '@/stores/workspaces.fixtures'

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))
vi.mock('@/services/workspaces.api', async () =>
  (await import('@/stores/workspaces.fixtures')).workspacesApiModule(),
)

describe('workspace credential updates', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('applies credentials_present from PATCH and toasts a live apply on running workspaces', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ credential_ids: [], credentials_present: false })]
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
      buildWorkspaceUpdateResult({
        updated_at: '2026-03-29T11:00:00.000Z',
        credential_ids: ['cred-1'],
        plugin_ids: [],
        credentials_present: true,
        credential_sync_status: 'synced',
        qemu_disk_size_gb: 50,
      }),
    )

    const success = await store.updateWorkspace('workspace-1', {
      credential_ids: ['cred-1'],
    })

    expect(success).toBe(true)
    const workspace = store.workspaces[0]
    expect(workspace?.credential_ids).toEqual(['cred-1'])
    expect(workspace?.credentials_present).toBe(true)
    expect(toast.success).toHaveBeenCalledWith(
      'Credentials updated',
      expect.objectContaining({
        description: 'Secrets were applied to the running workspace.',
      }),
    )
  })

  it('sends a new sharing and keeps the one the server stored', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ sharing: 'private' })]
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
      buildWorkspaceUpdateResult({ sharing: 'use', qemu_disk_size_gb: 50 }),
    )
    await expect(store.updateWorkspace('workspace-1', { sharing: 'use' })).resolves.toBe(true)
    expect(workspacesApi.updateWorkspace).toHaveBeenCalledWith('workspace-1', { sharing: 'use' })
    expect(store.workspaces[0]?.sharing).toBe('use')
  })

  it('sends plugin IDs in one workspace patch and warns when runner synchronization is pending', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ plugin_ids: [] })]
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
      buildWorkspaceUpdateResult({
        updated_at: '2026-03-29T11:00:00.000Z',
        credential_ids: ['cred-1'],
        plugin_ids: ['plugin-1'],
        credentials_present: false,
        credential_sync_status: 'pending',
        credential_sync_detail: 'Runner is offline.',
        qemu_disk_size_gb: 50,
      }),
    )
    const success = await store.updateWorkspace('workspace-1', {
      credential_ids: ['cred-1'],
      plugin_ids: ['plugin-1'],
    })
    expect(success).toBe(true)
    expect(workspacesApi.updateWorkspace).toHaveBeenCalledTimes(1)
    expect(workspacesApi.updateWorkspace).toHaveBeenCalledWith('workspace-1', {
      credential_ids: ['cred-1'],
      plugin_ids: ['plugin-1'],
    })
    expect(store.workspaces[0]?.plugin_ids).toEqual(['plugin-1'])
    expect(toast.warning).toHaveBeenCalledWith(
      'Workspace configuration saved',
      expect.objectContaining({ description: 'Runner is offline.' }),
    )
    expect(toast.error).not.toHaveBeenCalled()
  })

  it.for([
    ['stopped', 'The workspace settings were saved.'],
    ['running', 'The workspace settings were saved.'],
  ] as const)(
    'tells a %s workspace its settings were saved when the credential set stayed the same',
    async ([status, detail]) => {
      const store = useWorkspaceStore()
      store.workspaces = [makeWorkspace({ status, credential_ids: ['cred-1', 'cred-2'] })]
      vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
        buildWorkspaceUpdateResult({ credential_ids: ['cred-1', 'cred-2'], qemu_memory_mb: 1024 }),
      )
      await store.updateWorkspace('workspace-1', {
        name: 'Same',
        credential_ids: ['cred-2', 'cred-1'],
        qemu_memory_mb: 1024,
      })
      expect(toast.success).toHaveBeenCalledExactlyOnceWith(
        'Workspace updated',
        expect.objectContaining({ description: detail }),
      )
    },
  )

  it('names a running workspace renamed and resized in one save by its new name while it restarts', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [
      makeWorkspace({ status: 'running', name: 'Old name', credential_ids: ['cred-1'] }),
    ]
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
      buildWorkspaceUpdateResult({
        name: 'New name',
        active_operation: 'restarting',
        credential_ids: ['cred-1'],
        qemu_memory_mb: 1024,
      }),
    )
    await store.updateWorkspace('workspace-1', {
      name: 'New name',
      credential_ids: ['cred-1'],
      qemu_memory_mb: 1024,
    })
    expect(toast.info).toHaveBeenCalledExactlyOnceWith(
      'Workspace restarting',
      expect.objectContaining({
        description: 'New name is restarting to apply the new resources.',
      }),
    )
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('trims a new name, refuses a blank one and leaves a null name out of the patch', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ plugin_ids: [] })]
    vi.mocked(workspacesApi.updateWorkspace).mockResolvedValue(
      buildWorkspaceUpdateResult({ plugin_ids: ['plugin-1'] }),
    )
    await expect(store.updateWorkspace('workspace-1', { name: '  Renamed ' })).resolves.toBe(true)
    expect(workspacesApi.updateWorkspace).toHaveBeenLastCalledWith('workspace-1', {
      name: 'Renamed',
    })
    await expect(store.updateWorkspace('workspace-1', { name: '   ' })).resolves.toBe(false)
    expect(toast.error).toHaveBeenCalledWith(
      'Update failed',
      expect.objectContaining({ description: 'Workspace name must not be empty.' }),
    )
    await expect(
      store.updateWorkspace('workspace-1', { name: null, plugin_ids: ['plugin-1'] }),
    ).resolves.toBe(true)
    expect(workspacesApi.updateWorkspace).toHaveBeenLastCalledWith('workspace-1', {
      plugin_ids: ['plugin-1'],
    })
    expect(workspacesApi.updateWorkspace).toHaveBeenCalledTimes(2)
  })
})

describe('recreateWorkspace', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('requests the explicit version and shows the update label while running', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace()]
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([
      makeWorkspace({ active_operation: 'updating' }),
    ])
    vi.mocked(workspacesApi.recreateWorkspace).mockResolvedValue({
      workspace_id: 'workspace-1',
      task_id: 'task-1',
      active_operation: 'updating',
    })
    expect(await store.recreateWorkspace('workspace-1', 'v2')).toBe(true)
    expect(workspacesApi.recreateWorkspace).toHaveBeenCalledWith('workspace-1', 'v2')
    expect(toast.info).toHaveBeenCalled()
    expect(store.getWorkspaceTransitionLabel('workspace-1')).toBe('Updating…')
    expect(store.isWorkspaceTransitioning('workspace-1')).toBe(true)
  })

  it('reports conflicts and does nothing while another action runs', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ active_operation: 'stopping' })]
    expect(await store.recreateWorkspace('workspace-1', 'v1')).toBe(false)
    expect(workspacesApi.recreateWorkspace).not.toHaveBeenCalled()

    store.workspaces = [makeWorkspace()]
    vi.mocked(workspacesApi.recreateWorkspace).mockRejectedValue(
      new Error('A newer image version is available'),
    )
    expect(await store.recreateWorkspace('workspace-1', 'v1')).toBe(false)
    expect(toast.error).toHaveBeenCalled()
  })
})

describe('Windows license refusals', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('shows the server detail as is when creation or start is refused', async () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ status: 'stopped' })]
    const unavailable = 'All Windows licenses are in use.'
    vi.mocked(workspacesApi.createWorkspace).mockRejectedValue(
      new ApiRequestError(409, unavailable, 'windows_license_unavailable'),
    )
    expect(
      await store.createWorkspace({
        name: 'win',
        image_id: 'image-1',
        repos: [],
        credential_ids: [],
        plugin_ids: [],
      }),
    ).toBe(false)
    expect(toast.error).toHaveBeenCalledWith('Creation failed', {
      description: unavailable,
      duration: 8000,
    })

    const limit = 'The organization runs the maximum number of Windows workspaces.'
    vi.mocked(workspacesApi.resumeWorkspace).mockRejectedValue(
      new ApiRequestError(409, limit, 'windows_running_limit'),
    )
    await store.resumeWorkspace('workspace-1')
    expect(toast.error).toHaveBeenLastCalledWith('Resume failed', {
      description: limit,
      duration: 8000,
    })
    expect(store.pendingWorkspaceOperations['workspace-1']).toBeUndefined()
  })
})
