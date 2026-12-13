import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { Workspace } from '@opencuria/client/types/workspaces'

import { STORED, removeStored, writeStored } from '@/lib/browserStorage'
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

describe('workspace list loads', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  afterEach(() => {
    removeStored(STORED.activeOrganization)
  })

  it('keeps a load error while refreshes fail and clears it once one succeeds', async () => {
    const store = useWorkspaceStore()
    let fail!: (error: Error) => void
    vi.mocked(workspacesApi.listWorkspaces)
      .mockRejectedValueOnce(new Error('offline'))
      .mockReturnValueOnce(
        new Promise((_resolve, reject) => {
          fail = reject
        }),
      )
    await store.fetchWorkspaces()
    expect(store.error).toBe('offline')
    expect(store.loaded).toBe(true)
    const retry = store.fetchWorkspaces()
    // A refresh in flight does not hide the error it may not fix.
    expect(store.error).toBe('offline')
    fail(new Error('still offline'))
    await retry
    expect(store.error).toBe('still offline')
    vi.mocked(workspacesApi.listWorkspaces).mockResolvedValueOnce([makeWorkspace()])
    await store.fetchWorkspaces()
    expect(store.error).toBeNull()
  })

  it('forgets the load error of the previous organization', async () => {
    writeStored(STORED.activeOrganization, 'org-a')
    const store = useWorkspaceStore()
    vi.mocked(workspacesApi.listWorkspaces).mockRejectedValueOnce(new Error('offline'))
    await store.fetchWorkspaces()
    expect(store.error).toBe('offline')
    writeStored(STORED.activeOrganization, 'org-b')
    vi.mocked(workspacesApi.listWorkspaces).mockReturnValueOnce(new Promise(() => undefined))
    void store.fetchWorkspaces()
    expect(store.error).toBeNull()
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
