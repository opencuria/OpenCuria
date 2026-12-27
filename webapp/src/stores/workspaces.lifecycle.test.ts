import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { Workspace, WorkspaceStatus } from '@opencuria/client/types/workspaces'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { useWorkspaceStore } from '@/stores/workspaces'
import { getWorkspaceActionAvailability } from '@opencuria/chat-core/workspaceLifecycle'

const states: [WorkspaceStatus, string[]][] = [
  ['creating', []],
  ['running', ['stop', 'edit', 'capture', 'reset', 'remove']],
  ['stopped', ['start', 'edit', 'capture', 'reset', 'remove']],
  ['failed', ['edit', 'reset', 'remove']],
  ['pending_deletion', []],
  ['deleting', []],
  ['deleted', []],
  ['delete_failed', ['remove']],
]
let index = 0
const cases = states.flatMap(([status, onlineActions]) => {
  const removeOnly = onlineActions.filter((action) => action === 'remove')
  return [true, false].flatMap((runner_online) =>
    [false, true].map((intervention_required) => ({
      id: `F${String(++index).padStart(3, '0')}`,
      status,
      runner_online,
      intervention_required,
      enabled: intervention_required ? [] : runner_online ? onlineActions : removeOnly,
    })),
  )
})

beforeEach(() => setActivePinia(createPinia()))

describe('canonical lifecycle state/action matrix', () => {
  it.each(cases)('$id $status online=$runner_online recovery=$intervention_required', (row) => {
    const { status, runner_online, intervention_required } = row
    const workspace = buildWorkspace({
      id: 'workspace-matrix',
      status,
      runner_online,
      intervention_required,
      active_operation: null,
      credentials_present: false,
      base_image: {
        id: 'image-1',
        line_kind: 'captured',
        line_id: 'line',
        name: 'Image',
        version: 1,
        message: '',
        status: 'ready',
        latest_id: 'image-1',
        latest_version: 1,
        update_available: false,
      },
    })
    const store = useWorkspaceStore()
    store.workspaces = [workspace]
    const actions = getWorkspaceActionAvailability(
      workspace,
      store.isWorkspaceTransitioning(workspace.id),
    )
    expect(
      Object.entries(actions)
        .filter(([, enabled]) => enabled)
        .map(([action]) => action),
    ).toEqual(row.enabled)
    expect(store.canUseWorkspace(workspace.id)).toBe(
      row.status === 'running' && row.runner_online && !row.intervention_required,
    )
    expect(store.workspaceRuns(workspace.id)).toBe(
      row.status === 'running' && !row.intervention_required,
    )
    if (row.intervention_required)
      expect(store.getWorkspaceTransitionLabel(workspace.id)).toBe('Checking state')
  })

  it.each([
    ['F033', 'creating', 'Creating…'],
    ['F034', 'starting', 'Starting…'],
    ['F035', 'stopping', 'Stopping…'],
    ['F036', 'restarting', 'Restarting…'],
    ['F037', 'removing', 'Removing…'],
    ['F038', 'capturing_image', 'Capturing'],
    ['F039', 'resetting', 'Resetting…'],
    ['F040', 'updating', 'Updating…'],
    ['F041', 'synchronizing_credentials', 'Syncing credentials…'],
  ] as const)('%s active %s blocks every mutation', (_id, active_operation, label) => {
    const workspace = {
      id: 'workspace-operation',
      status: 'running',
      runner_online: true,
      active_operation,
      base_image: { id: 'image-1' },
    } as Workspace
    const store = useWorkspaceStore()
    store.workspaces = [workspace]
    expect(store.getWorkspaceTransitionLabel(workspace.id)).toBe(label)
    expect(Object.values(getWorkspaceActionAvailability(workspace))).not.toContain(true)
    expect(store.canUseWorkspace(workspace.id)).toBe(false)
    expect(store.workspaceRuns(workspace.id)).toBe(false)
  })
})
