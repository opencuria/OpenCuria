import { describe, expect, it, vi } from 'vitest'

import { makeWorkspace } from '@/stores/workspaces.fixtures'
import { createWorkspaceState, requestContext } from './state'

const organization = vi.hoisted(() => {
  const current: { id: string | null } = { id: 'org-1' }
  return current
})
vi.mock('@/lib/storedSession', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/storedSession')>()),
  activeOrganizationId: () => organization.id,
}))

describe('workspace store state', () => {
  it('finds a workspace in the list, else the open detail view', () => {
    const state = createWorkspaceState()
    state.workspaces.value = [makeWorkspace({ id: 'listed', name: 'From list' })]
    state.activeWorkspace.value = makeWorkspace({ id: 'open', name: 'Open' })
    expect(state.findWorkspace('listed')?.name).toBe('From list')
    expect(state.findWorkspace('open')?.name).toBe('Open')
    expect(state.findWorkspace('missing')).toBeNull()
  })

  it('patches the list entry and the open detail view of a workspace', () => {
    const state = createWorkspaceState()
    state.workspaces.value = [makeWorkspace({ id: 'w1' }), makeWorkspace({ id: 'w2' })]
    state.activeWorkspace.value = makeWorkspace({ id: 'w1' })
    state.patchWorkspace('w1', (workspace) => {
      workspace.name = 'Renamed'
    })
    expect(state.workspaces.value.map((workspace) => workspace.name)).toEqual([
      'Renamed',
      'Workspace',
    ])
    expect(state.activeWorkspace.value.name).toBe('Renamed')
    state.patchWorkspace('w2', (workspace) => {
      workspace.name = 'Second'
    })
    expect(state.activeWorkspace.value.name).toBe('Renamed')
  })

  it('names the organization requests run for', () => {
    organization.id = 'org-9'
    expect(requestContext()).toBe('org-9')
    organization.id = null
    expect(requestContext()).toBe('')
  })
})
