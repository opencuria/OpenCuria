import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, nextTick, reactive } from 'vue'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ChatSidebar from './ChatSidebar.vue'

import { SidebarProvider } from '@/components/ui/sidebar'
import type { HarnessConversation } from '@opencuria/chat-core/harness'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { present } from '@/components/queries.fixtures'
import { subscribeToWorkspace } from '@/services/socket'

enableAutoUnmount(afterEach)

const authStore = {
  organizations: [{ id: 'org-1', name: 'Acme', role: 'admin' }],
  activeOrganization: { id: 'org-1', name: 'Acme', role: 'admin' },
  activeOrganizationId: 'org-1',
  isAdmin: true,
  user: { id: 1, email: 'admin@example.com', first_name: '', last_name: '' },
  setActiveOrganization: vi.fn(),
  logout: vi.fn(),
}

const RECONNECTED = 'reconnected'
const socketHandlers = new Map<string, (data: unknown) => void>()

const workspaceStore = {
  error: null as string | null,
  getWorkspaceTransitionLabel: vi.fn<(id: string) => string | null>(() => null),
  isWorkspaceTransitioning: vi.fn<(id: string) => boolean>(() => false),
  workspaces: [
    {
      id: 'ws-1',
      name: 'Alpha',
      status: 'running',
      runner_online: true,
      last_activity_at: new Date().toISOString(),
      has_active_session: false,
      active_operation: null,
    },
    {
      id: 'ws-2',
      name: 'Beta',
      status: 'stopped',
      runner_online: false,
      last_activity_at: new Date().toISOString(),
      has_active_session: false,
      active_operation: null,
    },
  ],
  fetchWorkspaces: vi.fn(),
  handleStatusChanged: vi.fn(),
  handleOperationChanged: vi.fn(),
  updateWorkspaceRunnerOnline: vi.fn(),
  handleWorkspaceError: vi.fn(),
}

const defaultConversation: HarnessConversation = {
  harness_id: 'native',
  reasoning_effort: '',
  manual_unread: false,
  needs_attention: false,
  attention_kind: '',
  session_id: 's-1',
  workspace_id: 'ws-1',
  workspace_name: 'Alpha',
  title: 'First chat',
  status: 'idle',
  mode: 'build',
  agent_name: 'build',
  model: '',
  unread: true,
  updated_at: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
  last_message_at: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
}

const conversationStore = {
  error: null as string | null,
  conversations: [defaultConversation] as HarnessConversation[],
  uniqueWorkspaceIds: ['ws-1'],
  fetchConversations: vi.fn(),
  scheduleAttentionRefresh: vi.fn(),
  markAsRead: vi.fn(),
  markAsUnread: vi.fn(),
  updateSessionStatus: vi.fn(),
}

const harnessStore = {
  viewingSessionId: null,
  renameSession: vi.fn(),
  removeSession: vi.fn(),
  handleSessionStatus: vi.fn(),
}

const routerPush = vi.fn()
const currentRoute = reactive({
  path: '/',
  name: 'home',
  params: {},
  query: {},
  meta: {},
})

vi.mock('vue-router', () => ({
  RouterLink: {
    name: 'RouterLink',
    template: '<a><slot /></a>',
  },
  useRoute: () => currentRoute,
  useRouter: () => ({
    go: vi.fn(),
    push: routerPush,
  }),
}))

vi.mock('@/composables/useTheme', () => ({
  useTheme: () => ({
    mode: { value: 'light' },
    setTheme: vi.fn(),
  }),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => authStore,
}))

vi.mock('@/stores/workspaces', () => ({
  useWorkspaceStore: () => workspaceStore,
}))

vi.mock('@/stores/harnessConversations', () => ({
  useHarnessConversationStore: () => conversationStore,
}))

vi.mock('@/stores/harness', () => ({
  useHarnessStore: () => harnessStore,
}))

vi.mock('@/services/socket', () => ({
  connect: vi.fn(),
  disconnect: vi.fn(),
  isConnected: { value: true },
  subscribeToWorkspace: vi.fn(() => vi.fn()),
  onEvent: (event: string, handler: (data: unknown) => void) => {
    socketHandlers.set(event, handler)
    return () => socketHandlers.delete(event)
  },
  onReconnect: (handler: () => void) => {
    socketHandlers.set(RECONNECTED, handler)
    return () => socketHandlers.delete(RECONNECTED)
  },
}))

const SidebarTestWrapper = defineComponent({
  components: { SidebarProvider, ChatSidebar },
  template: '<SidebarProvider><ChatSidebar /></SidebarProvider>',
})

const sidebarStubs = {
  OpenCuriaLogo: true,
  CommandPalette: true,
  Tooltip: { template: '<div><slot /></div>' },
  TooltipContent: true,
  TooltipTrigger: { template: '<div><slot /></div>' },
  TooltipProvider: { template: '<div><slot /></div>' },
  ...dropdownMenuStubs,
  DropdownMenuItem: {
    props: ['disabled'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  },
  DropdownMenuSeparator: true,
}

function mountSidebar() {
  setActivePinia(createPinia())
  return mount(SidebarTestWrapper, {
    global: { stubs: sidebarStubs },
  })
}

function makeConversation(overrides: Partial<HarnessConversation> = {}): HarnessConversation {
  return {
    ...defaultConversation,
    unread: false,
    ...overrides,
  }
}

describe('ChatSidebar', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.assign(currentRoute, { path: '/', name: 'home', params: {}, query: {} })
    workspaceStore.getWorkspaceTransitionLabel.mockReturnValue(null)
    workspaceStore.isWorkspaceTransitioning.mockReturnValue(false)
    conversationStore.conversations = [makeConversation({ unread: true })]
    conversationStore.uniqueWorkspaceIds = ['ws-1']
    conversationStore.error = null
    workspaceStore.error = null
    workspaceStore.workspaces = [
      {
        id: 'ws-1',
        name: 'Alpha',
        status: 'running',
        runner_online: true,
        last_activity_at: new Date().toISOString(),
        has_active_session: false,
        active_operation: null,
      },
      {
        id: 'ws-2',
        name: 'Beta',
        status: 'stopped',
        runner_online: false,
        last_activity_at: new Date().toISOString(),
        has_active_session: false,
        active_operation: null,
      },
    ]
  })

  it('shows unread chats in their workspace and hides empty stopped workspaces', () => {
    const wrapper = mountSidebar()

    expect(wrapper.find('[data-testid="active-section"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="time-list"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="workspace-section"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('First chat')
    expect(wrapper.text()).toContain('Alpha')
    expect(wrapper.text()).toContain('All workspaces (2)')
    expect(wrapper.text()).not.toContain('Beta')
    expect(wrapper.text()).not.toContain('No chats yet')
    expect(wrapper.get('[data-testid="inbox-count"]').text()).toBe('1')
    expect(wrapper.findAll('[data-testid="inbox-result-icon"]')).toHaveLength(1)
    expect(wrapper.findAll('[data-testid="unread-dot"]')).toHaveLength(1)
  })

  it('shows why the workspaces or chats could not be loaded', () => {
    const loadError = '[data-testid="workspaces-load-error"]'
    expect(mountSidebar().find(loadError).exists()).toBe(false)
    conversationStore.error = 'Failed to load conversations'
    expect(mountSidebar().get(loadError).text()).toBe('Failed to load conversations')
    workspaceStore.error = 'Failed to load workspaces'
    expect(mountSidebar().get(loadError).text()).toBe('Failed to load workspaces')
  })

  it('passes workspace lifecycle events to the typed store handlers', () => {
    mountSidebar()
    workspaceStore.fetchWorkspaces.mockClear()
    const status = { workspace_id: 'ws-1', status: 'stopped', credentials_present: false }
    const operation = { workspace_id: 'ws-1', active_operation: 'stopping' }

    socketHandlers.get('workspace:status_changed')?.(status)
    socketHandlers.get('workspace:operation_changed')?.(operation)
    socketHandlers.get('workspace:status_changed')?.({ workspace_id: 'ws-new', status: 'creating' })

    expect(workspaceStore.handleStatusChanged).toHaveBeenCalledExactlyOnceWith(status)
    expect(workspaceStore.handleOperationChanged).toHaveBeenCalledExactlyOnceWith(operation)
    expect(workspaceStore.fetchWorkspaces).toHaveBeenCalledOnce()
  })

  it('follows only workspaces it may use and reloads when a share changes', () => {
    conversationStore.uniqueWorkspaceIds = []
    const shared = {
      ...present(workspaceStore.workspaces[0]),
      id: 'ws-previews',
      name: 'Shared',
      status: 'running',
      runner_online: true,
      last_activity_at: new Date().toISOString(),
      has_active_session: false,
      access: 'previews' as const,
    }
    workspaceStore.workspaces = [...workspaceStore.workspaces, shared]
    mountSidebar()
    const followed = vi.mocked(subscribeToWorkspace).mock.calls.map(([id]) => id)
    expect(followed).toContain('ws-1')
    expect(followed).not.toContain('ws-previews')

    workspaceStore.fetchWorkspaces.mockClear()
    conversationStore.fetchConversations.mockClear()
    socketHandlers.get('workspace:sharing_changed')?.({ workspace_id: 'ws-9', sharing: 'use' })
    expect(workspaceStore.fetchWorkspaces).toHaveBeenCalledOnce()
    expect(conversationStore.fetchConversations).toHaveBeenCalledOnce()
  })

  it('asks for its lists afresh after an interruption', () => {
    mountSidebar()
    workspaceStore.fetchWorkspaces.mockClear()
    socketHandlers.get(RECONNECTED)?.({})
    expect(workspaceStore.fetchWorkspaces).toHaveBeenCalledOnce()
    // A request from before the interruption may still be on its way.
    expect(conversationStore.scheduleAttentionRefresh).toHaveBeenCalledOnce()
  })

  it('shows action-required chats at the top and in their workspace', () => {
    conversationStore.conversations = [
      makeConversation({
        session_id: 's-gate',
        title: 'Needs a permission',
        status: 'busy',
        needs_attention: true,
        attention_kind: 'permission',
      }),
    ]
    const wrapper = mountSidebar()

    expect(wrapper.find('[data-testid="inbox-section"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="inbox-section"]').text()).toContain('Inbox')
    expect(wrapper.text()).toContain('Needs a permission')
    expect(wrapper.findAll('[data-testid="attention-icon"]')).toHaveLength(2)
    expect(wrapper.get('[data-testid="workspace-conversation-group"]').text()).toContain(
      'Needs a permission',
    )
    expect(wrapper.find('[data-testid="active-section"]').exists()).toBe(false)
  })

  it('hides stopped-workspace chats even when they require action', () => {
    conversationStore.conversations = [
      makeConversation({ workspace_id: 'ws-2', workspace_name: 'Beta', needs_attention: true }),
    ]
    const wrapper = mountSidebar()
    expect(wrapper.find('[data-testid="inbox-section"]').exists()).toBe(false)
    expect(wrapper.find('[aria-label="Open workspace Beta"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('First chat')
  })

  it('shows stopped history only while its workspace detail route is open', async () => {
    Object.assign(currentRoute, {
      path: '/workspaces/ws-2',
      name: 'workspace-detail',
      params: { id: 'ws-2' },
      query: { session: 's-2' },
    })
    conversationStore.conversations = [
      makeConversation({ session_id: 's-2', workspace_id: 'ws-2', title: 'Archived chat' }),
    ]
    const wrapper = mountSidebar()
    const stopped = wrapper.get('[data-workspace-id="ws-2"]')
    expect(stopped.get('[data-testid="workspace-row"]').attributes('title')).toBe(
      'Beta — Runner offline',
    )
    expect(stopped.get('[data-testid="workspace-row"]').text()).toContain('Runner offline')
    const chat = stopped.get('[aria-label="Open chat Archived chat"]')
    expect(chat.attributes('aria-selected')).toBe('true')
    await chat.trigger('click')
    expect(routerPush).toHaveBeenLastCalledWith({
      path: '/workspaces/ws-2',
      query: { session: 's-2' },
    })

    // A retained parameter on another route must not retain stopped history.
    currentRoute.name = 'home'
    await nextTick()
    expect(wrapper.find('[data-workspace-id="ws-2"]').exists()).toBe(false)
    expect(wrapper.find('[data-workspace-id="ws-1"]').exists()).toBe(true)
  })

  it('combines gates and idle unread across workspaces with one count and no busy results', () => {
    conversationStore.conversations = [
      makeConversation({ session_id: 'build', unread: true }),
      makeConversation({
        session_id: 'stopped-plan',
        title: 'Archived plan',
        workspace_id: 'ws-2',
        workspace_name: 'Beta',
        unread: true,
        mode: 'plan',
        agent_name: 'plan',
      }),
      makeConversation({
        session_id: 'question',
        status: 'busy',
        unread: true,
        needs_attention: true,
        attention_kind: 'question',
      }),
      makeConversation({
        session_id: 'busy',
        title: 'Still running',
        status: 'busy',
        unread: true,
        manual_unread: true,
      }),
      makeConversation({ session_id: 'read', title: 'Read chat' }),
    ]
    const wrapper = mountSidebar()
    const inbox = wrapper.get('[data-testid="inbox-section"]')
    expect(wrapper.get('[data-testid="inbox-count"]').text()).toBe('3')
    expect(inbox.findAll('[data-testid="conversation-row"]')).toHaveLength(3)
    expect(inbox.findAll('[data-testid="attention-icon"]')).toHaveLength(1)
    expect(
      inbox
        .findAll('[data-testid="inbox-result-icon"]')
        .map((icon) => icon.attributes('data-kind')),
    ).toEqual(['build', 'plan'])
    expect(inbox.text()).toContain('Archived plan')
    expect(inbox.text()).not.toContain('Still running')
    expect(inbox.text()).not.toContain('Read chat')
    expect(wrapper.find('[aria-label="Open workspace Beta"]').exists()).toBe(false)
    expect(
      wrapper
        .get('[data-testid="workspace-conversation-list"]')
        .find('[data-testid="inbox-result-icon"]')
        .exists(),
    ).toBe(false)
  })

  it('keeps collapsed inbox results readable while capture disables their mutations', async () => {
    workspaceStore.isWorkspaceTransitioning.mockImplementation((id) => id === 'ws-1')
    workspaceStore.getWorkspaceTransitionLabel.mockImplementation((id) =>
      id === 'ws-1' ? 'Capturing' : null,
    )
    const wrapper = mountSidebar()
    await wrapper.get('[aria-label="Collapse workspace Alpha"]').trigger('click')
    const group = wrapper.get('[data-testid="workspace-conversation-group"]')
    expect(group.find('[data-testid="conversation-row"]').exists()).toBe(false)
    expect(group.find('[data-testid="workspace-busy"]').exists()).toBe(true)
    expect(group.get('[data-testid="workspace-row"]').attributes('title')).toBe('Alpha — Capturing')
    const inbox = wrapper.get('[data-testid="inbox-section"]')
    expect(inbox.get('[data-testid="inbox-result-icon"]').attributes('data-kind')).toBe('build')
    for (const label of ['Rename', 'Delete']) {
      const action = present(inbox.findAll('button').find((button) => button.text() === label))
      expect(action.attributes('disabled')).toBeDefined()
      await action.trigger('click')
    }
    expect(inbox.find('[data-testid="conversation-rename-input"]').exists()).toBe(false)
    expect(harnessStore.renameSession).not.toHaveBeenCalled()
    expect(harnessStore.removeSession).not.toHaveBeenCalled()
    await inbox.get('[data-testid="mark-read-item"]').trigger('click')
    expect(conversationStore.markAsRead).toHaveBeenCalledWith('s-1')
    await inbox.get('[data-testid="conversation-row"]').trigger('keydown.enter')
    expect(routerPush).toHaveBeenCalledWith({
      path: '/workspaces/ws-1',
      query: { session: 's-1' },
    })
  })
})
