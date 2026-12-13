import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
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

describe('workspace transition state', () => {
  it('F076 labels accepted offline removal as queued until runner reconnection', async () => {
    setActivePinia(createPinia())
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ runner_online: false })]
    vi.mocked(workspacesApi.deleteWorkspace).mockResolvedValue({
      id: 'remove-task',
      runner_id: 'runner-1',
      workspace_id: 'workspace-1',
      type: 'remove_workspace',
      status: 'pending',
      error: '',
      created_at: '2026-03-29T10:00:00.000Z',
      completed_at: null,
    })
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValue([
      makeWorkspace({
        runner_online: false,
        status: 'pending_deletion',
        active_operation: 'removing',
      }),
    ])
    await store.removeWorkspace('workspace-1')
    expect(store.getWorkspaceTransitionLabel('workspace-1')).toBe('Removal queued')
    expect(store.isWorkspaceTransitioning('workspace-1')).toBe(true)
    expect(toast.info).toHaveBeenCalledWith(
      'Removal queued',
      expect.objectContaining({
        description: 'Removal continues when the runner reconnects.',
      }),
    )
  })
  it('F082 fences persisted lifecycle transitions even without an operation event', async () => {
    setActivePinia(createPinia())
    const store = useWorkspaceStore()
    for (const [status, label] of [
      ['creating', 'Creating…'],
      ['pending_deletion', 'Removal queued'],
      ['deleting', 'Removing…'],
      ['deleted', null],
    ] as const) {
      store.workspaces = [makeWorkspace({ status, active_operation: null })]
      expect(store.isWorkspaceTransitioning('workspace-1')).toBe(true)
      expect(store.canUseWorkspace('workspace-1')).toBe(false)
      expect(store.getWorkspaceTransitionLabel('workspace-1')).toBe(label)
      expect(await store.updateWorkspace('workspace-1', { name: 'unsafe' })).toBe(false)
    }
  })
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('treats deleted workspaces as completed removals', () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ id: 'workspace-remove' })]
    store.pendingWorkspaceOperations['workspace-remove'] = {
      operation: 'remove',
      expectedStatus: 'deleted',
    }

    store.updateWorkspaceStatus('workspace-remove', 'deleted')

    expect(store.pendingWorkspaceOperations['workspace-remove']).toBeUndefined()
    expect(store.workspaces.map((workspace) => workspace.status)).toEqual(['deleted'])
    expect(store.isWorkspaceTransitioning('workspace-remove')).toBe(true)
  })
})
