import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'

import WorkspaceDetailView from './WorkspaceDetailView.vue'

enableAutoUnmount(afterEach)

const socket = vi.hoisted(() => ({
  handlers: new Map<string, (data: Record<string, unknown>) => void>(),
  reconnect: null as (() => void) | null,
  released: 0,
}))
vi.mock('@/services/socket', () => ({
  subscribeToWorkspace: () => () => {
    socket.released += 1
  },
  onEvent: (event: string, handler: (data: Record<string, unknown>) => void) => {
    socket.handlers.set(event, handler)
    return () => socket.handlers.delete(event)
  },
  onReconnect: (handler: () => void) => {
    socket.reconnect = handler
    return () => (socket.reconnect = null)
  },
}))

const workspaces = reactive({
  activeWorkspace: null as Workspace | null,
  loading: false,
  error: null as string | null,
  fetchWorkspaceDetail: vi.fn(() => Promise.resolve()),
  canUseWorkspace: vi.fn(() => true),
  workspaceRuns: vi.fn(() => true),
  getWorkspaceTransitionLabel: vi.fn((): string | null => null),
  handleStatusChanged: vi.fn(),
  handleOperationChanged: vi.fn(),
  handleWorkspaceError: vi.fn(),
  updateWorkspaceRunnerOnline: vi.fn(),
  removeWorkspace: vi.fn(),
  resumeWorkspace: vi.fn(),
  stopWorkspace: vi.fn(),
  renameWorkspace: vi.fn(() => Promise.resolve()),
})
const harness = reactive({
  activeSession: null as HarnessSession | null,
  activeSessionLineage: [] as HarnessSession[],
  setActiveSession: vi.fn(),
  reset: vi.fn(),
})
const processes = reactive({
  runningCountFor: () => 2,
  fetchProcesses: vi.fn(),
  handleStatusChanged: vi.fn(),
  handleRemoved: vi.fn(),
  clearWorkspace: vi.fn(),
  reset: vi.fn(),
})
const runners = reactive({ runners: [] as unknown[], fetchRunners: vi.fn(() => Promise.resolve()) })
/** Records whether the dialog focused the disk when it was shown. */
const showEditDialog = vi.fn<(focusDisk: boolean) => Promise<void>>(() => Promise.resolve())
vi.mock('@/stores/workspaces', () => ({ useWorkspaceStore: () => workspaces }))
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))
vi.mock('@/stores/harnessConversations', () => ({
  useHarnessConversationStore: () => ({ conversations: [] }),
}))
vi.mock('@/stores/processes', () => ({ useProcessesStore: () => processes }))
vi.mock('@/stores/sidePanel', () => ({
  useSidePanelStore: () => ({ isOpen: false, toggle: vi.fn() }),
}))
vi.mock('@/stores/runners', () => ({ useRunnerStore: () => runners }))

const HeaderStub = {
  name: 'WorkspaceChatHeader',
  props: [
    'workspace',
    'activeChatTitle',
    'transitionLabel',
    'autoStopLabel',
    'runnerOffline',
    'runningProcessCount',
  ],
  template: '<header data-testid="header" />',
}
const stubs = {
  WorkspaceToolsSplit: {
    template:
      '<div><div data-testid="chat-header"><slot name="chat-header" /></div><slot name="header" /><slot /></div>',
  },
  WorkspaceChatHeader: HeaderStub,
  HarnessChatPanel: true,
  EditWorkspaceDialog: {
    props: { focusDisk: Boolean },
    methods: {
      show(this: { focusDisk: boolean }) {
        return showEditDialog(this.focusDisk)
      },
    },
    template: '<div data-testid="edit" />',
  },
  WorkspaceImageInstanceDialog: true,
  WorkspaceRecreateDialog: true,
  ConfirmDialog: {
    props: ['open'],
    emits: ['confirm'],
    template:
      '<button data-testid="confirm" :data-open="String(open)" @click="$emit(\'confirm\')" />',
  },
  LoadingSpinner: { template: '<span data-testid="spinner" />' },
  WorkspacePreviewsOnly: {
    props: ['workspace'],
    template: '<section data-testid="previews-only">{{ workspace.name }}</section>',
  },
}

async function mountView(id = 'ws-1') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/workspaces', component: { template: '<div />' } },
      { path: '/workspaces/:id', component: WorkspaceDetailView },
    ],
  })
  await router.push(`/workspaces/${id}`)
  const wrapper = mount(WorkspaceDetailView, { global: { plugins: [router], stubs } })
  await flushPromises()
  return { router, wrapper, header: () => wrapper.getComponent(HeaderStub) }
}

function emit(event: string, data: Record<string, unknown>): void {
  socket.handlers.get(event)?.(data)
}

beforeEach(() => {
  vi.clearAllMocks()
  socket.handlers.clear()
  socket.released = 0
  workspaces.activeWorkspace = buildWorkspace({ id: 'ws-1', name: 'Alpha' })
  workspaces.loading = false
  workspaces.error = null
  workspaces.canUseWorkspace.mockReturnValue(true)
  workspaces.workspaceRuns.mockReturnValue(true)
  workspaces.getWorkspaceTransitionLabel.mockReturnValue(null)
  harness.activeSession = null
  harness.activeSessionLineage = []
  runners.runners = []
})

describe('WorkspaceDetailView', () => {
  it('loads the workspace and follows its socket events only', async () => {
    await mountView()
    expect(workspaces.fetchWorkspaceDetail).toHaveBeenCalledWith('ws-1')
    emit('workspace:status_changed', { workspace_id: 'ws-1', status: 'stopped' })
    emit('workspace:status_changed', { workspace_id: 'ws-2', status: 'stopped' })
    emit('workspace:operation_changed', { workspace_id: 'ws-1', operation: null })
    emit('workspace:error', { workspace_id: 'ws-1', error: 'Disk full' })
    emit('runner:offline', { workspace_id: 'ws-1' })
    emit('runner:online', { workspace_id: 'ws-1' })
    emit('process:removed', { workspace_id: 'ws-1', process_id: 'p' })
    expect(workspaces.handleStatusChanged).toHaveBeenCalledTimes(1)
    expect(workspaces.handleOperationChanged).toHaveBeenCalledTimes(1)
    expect(workspaces.handleWorkspaceError).toHaveBeenCalledWith('ws-1', 'Disk full')
    expect(workspaces.updateWorkspaceRunnerOnline.mock.calls).toEqual([
      ['ws-1', false],
      ['ws-1', true],
    ])
    expect(processes.handleRemoved).toHaveBeenCalled()
    // What happened without the connection is read once it is back.
    socket.reconnect?.()
    expect(workspaces.fetchWorkspaceDetail).toHaveBeenCalledTimes(2)
    expect(processes.fetchProcesses).toHaveBeenLastCalledWith('ws-1', { live: false })
  })

  it('shows only the previews of a workspace shared for previews', async () => {
    workspaces.activeWorkspace = buildWorkspace({ id: 'ws-1', name: 'Alpha', access: 'previews' })
    const { wrapper } = await mountView()
    expect(wrapper.get('[data-testid="previews-only"]').text()).toBe('Alpha')
    expect(wrapper.find('[data-testid="header"]').exists()).toBe(false)
  })

  it('reloads the workspace when its sharing changes', async () => {
    workspaces.activeWorkspace = buildWorkspace({ id: 'ws-1', access: 'use' })
    const { wrapper } = await mountView()
    expect(wrapper.find('[data-testid="previews-only"]').exists()).toBe(false)
    emit('workspace:sharing_changed', { workspace_id: 'ws-2', sharing: 'use' })
    expect(workspaces.fetchWorkspaceDetail).toHaveBeenCalledTimes(1)
    emit('workspace:sharing_changed', { workspace_id: 'ws-1', sharing: 'previews' })
    expect(workspaces.fetchWorkspaceDetail).toHaveBeenCalledTimes(2)
  })

  it('shows loading and errors before a workspace is there', async () => {
    workspaces.activeWorkspace = null
    workspaces.loading = true
    const loading = await mountView()
    expect(loading.wrapper.find('[data-testid="spinner"]').exists()).toBe(true)
    workspaces.loading = false
    workspaces.error = 'Not found'
    await flushPromises()
    expect(loading.wrapper.text()).toContain('Not found')
    await loading.wrapper
      .findAll('button')
      .find((button) => button.text() === 'Back')
      ?.trigger('click')
    await flushPromises()
    expect(loading.router.currentRoute.value.path).toBe('/workspaces')
  })

  it('starts, stops, renames and removes the workspace from the header', async () => {
    const { header, wrapper } = await mountView()
    header().vm.$emit('start-workspace')
    header().vm.$emit('stop-workspace')
    header().vm.$emit('save-workspace-name', '  Beta  ')
    header().vm.$emit('save-workspace-name', 'Alpha')
    header().vm.$emit('delete-workspace')
    await flushPromises()
    expect(workspaces.resumeWorkspace).toHaveBeenCalledWith('ws-1')
    expect(workspaces.stopWorkspace).toHaveBeenCalledWith('ws-1')
    expect(workspaces.renameWorkspace).toHaveBeenCalledTimes(1)
    expect(workspaces.renameWorkspace).toHaveBeenCalledWith('ws-1', 'Beta')
    expect(wrapper.get('[data-testid="confirm"]').attributes('data-open')).toBe('true')
    await wrapper.get('[data-testid="confirm"]').trigger('click')
    expect(workspaces.removeWorkspace).toHaveBeenCalledWith('ws-1')
  })

  it('does not rename while the workspace changes state', async () => {
    workspaces.getWorkspaceTransitionLabel.mockReturnValue('Stopping…')
    const { header } = await mountView()
    header().vm.$emit('save-workspace-name', 'Beta')
    expect(workspaces.renameWorkspace).not.toHaveBeenCalled()
    expect(header().props('transitionLabel')).toBe('Stopping…')
  })

  it('loads runner limits before opening the disk dialog and toggles processes', async () => {
    const { header } = await mountView()
    runners.fetchRunners.mockImplementationOnce(() => {
      expect(showEditDialog).not.toHaveBeenCalled()
      return Promise.resolve()
    })
    header().vm.$emit('increase-disk')
    await flushPromises()
    expect(runners.fetchRunners).toHaveBeenCalledOnce()
    expect(showEditDialog.mock.calls).toEqual([[true]])
    header().vm.$emit('toggle-processes')
    expect(processes.fetchProcesses).toHaveBeenCalledWith('ws-1')
    expect(header().props('runningProcessCount')).toBe(2)
  })

  it('opens the workspace settings from the header without focusing the disk', async () => {
    const { header } = await mountView()
    header().vm.$emit('edit-workspace')
    await flushPromises()
    expect(runners.fetchRunners).toHaveBeenCalledOnce()
    runners.runners = [{ id: 'runner-1' }]
    header().vm.$emit('increase-disk')
    await flushPromises()
    header().vm.$emit('edit-workspace')
    await flushPromises()
    expect(showEditDialog.mock.calls).toEqual([[false], [true], [false]])
    expect(runners.fetchRunners).toHaveBeenCalledOnce()
  })

  it('names an auto stop within ten minutes and a runner that went offline', async () => {
    workspaces.activeWorkspace = buildWorkspace({
      id: 'ws-1',
      auto_stop_at: new Date(Date.now() + 5 * 60_000).toISOString(),
      runner_online: false,
    })
    const soon = await mountView()
    expect(soon.header().props('autoStopLabel')).toMatch(/^Stops /)
    expect(soon.header().props('runnerOffline')).toBe(true)
    workspaces.activeWorkspace = buildWorkspace({
      id: 'ws-1',
      auto_stop_at: new Date(Date.now() + 60 * 60_000).toISOString(),
    })
    const later = await mountView()
    expect(later.header().props('autoStopLabel')).toBeNull()
  })

  it('goes back to the direct parent of a nested subagent chat', async () => {
    const root = buildHarnessSession({ id: 'root', workspace_id: 'ws-1', title: 'Plan' })
    const mid = buildHarnessSession({
      id: 'mid',
      workspace_id: 'ws-1',
      parent_id: 'root',
      title: 'Research',
    })
    const child = buildHarnessSession({
      id: 'child',
      workspace_id: 'ws-1',
      parent_id: 'mid',
      title: 'Explore',
    })
    harness.activeSession = child
    harness.activeSessionLineage = [root, mid, child]
    const { wrapper } = await mountView()
    const back = wrapper.get('[data-testid="sidebar-chat-back-to-parent"]')
    expect(back.attributes('title')).toBe('Back to Research')
    expect(wrapper.get('[data-testid="chat-header"]').text()).toContain('Explore')
    await back.trigger('click')
    expect(harness.setActiveSession).toHaveBeenCalledWith('mid')
  })

  it('falls back to the parent id while the lineage is unknown', async () => {
    harness.activeSession = buildHarnessSession({
      id: 'child',
      workspace_id: 'ws-1',
      parent_id: 'root',
    })
    harness.activeSessionLineage = []
    const { wrapper } = await mountView()
    const back = wrapper.get('[data-testid="sidebar-chat-back-to-parent"]')
    expect(back.attributes('title')).toBe('Back to parent chat')
    await back.trigger('click')
    expect(harness.setActiveSession).toHaveBeenCalledWith('root')
  })

  it('resets the stores when leaving or switching workspaces', async () => {
    const { router, wrapper } = await mountView()
    await router.push('/workspaces/ws-2')
    await flushPromises()
    expect(processes.clearWorkspace).toHaveBeenCalledWith('ws-1')
    expect(harness.reset).toHaveBeenCalledTimes(1)
    expect(workspaces.fetchWorkspaceDetail).toHaveBeenLastCalledWith('ws-2')
    wrapper.unmount()
    expect(processes.reset).toHaveBeenCalled()
    expect(harness.reset).toHaveBeenCalledTimes(2)
    expect(workspaces.activeWorkspace).toBeNull()
    expect(socket.released).toBe(2)
  })
})
