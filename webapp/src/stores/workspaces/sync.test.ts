import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { Workspace } from '@opencuria/client/types/workspaces'

import * as workspacesApi from '@/services/workspaces.api'
import { useWorkspaceStore } from '@/stores/workspaces'
import { makeWorkspace } from '@/stores/workspaces.fixtures'

vi.mock('@/services/workspaces.api', async () =>
  (await import('@/stores/workspaces.fixtures')).workspacesApiModule(),
)

describe('workspace detail loads', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('coalesces workspace detail requests and ignores an older route response', async () => {
    const store = useWorkspaceStore()
    const first = makeWorkspace({ id: 'workspace-1', name: 'first' })
    const second = makeWorkspace({ id: 'workspace-2', name: 'second' })
    let resolveFirst!: (value: Workspace) => void
    vi.mocked(workspacesApi.getWorkspace).mockImplementation((id) =>
      id === 'workspace-1'
        ? new Promise((resolve) => {
            resolveFirst = resolve
          })
        : Promise.resolve(second),
    )
    const a = store.fetchWorkspaceDetail('workspace-1')
    const duplicate = store.fetchWorkspaceDetail('workspace-1')
    expect(workspacesApi.getWorkspace).toHaveBeenCalledTimes(1)
    await store.fetchWorkspaceDetail('workspace-2')
    resolveFirst(first)
    await Promise.all([a, duplicate])
    expect(store.activeWorkspace?.id).toBe('workspace-2')
  })
})

describe('workspace socket events', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('applies the statuses and operations of socket events', () => {
    const store = useWorkspaceStore()
    store.workspaces = [makeWorkspace({ id: 'ws-1', status: 'running', active_operation: null })]
    store.handleStatusChanged({ workspace_id: 'ws-1', status: 'stopped' })
    store.handleOperationChanged({ workspace_id: 'ws-1', active_operation: 'starting' })
    expect(store.workspaces[0]).toMatchObject({ status: 'stopped', active_operation: 'starting' })

    store.handleOperationChanged({ workspace_id: 'ws-1', active_operation: null })
    expect(store.workspaces[0]?.active_operation).toBeNull()
  })
})
