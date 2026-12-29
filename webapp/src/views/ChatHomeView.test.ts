import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, reactive, type PropType } from 'vue'

import ChatHomeView from './ChatHomeView.vue'
import CreateWorkspaceDialog from '@/components/workspaces/CreateWorkspaceDialog.vue'
import WorkspacePicker from '@/components/workspaces/WorkspacePicker.vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { clearComposerTransition, isComposerTransitionPending } from '@/lib/composerTransition'
import { STORED, removeStored } from '@/lib/browserStorage'
import { subscribeToWorkspace } from '@/services/socket'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import type { ComposerDraft } from '@/components/chat/composerDraft'
import type { ComposerRunState } from '@/composables/composer/useComposerAvailability'
import type { FileNode } from '@/types'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useUnsentMessageStore } from '@/stores/unsentMessages'

const workspaceStore = reactive({
  isWorkspaceTransitioning(id: string): boolean {
    return Boolean(this.workspaces.find((w) => w.id === id)?.active_operation)
  },
  canUseWorkspace(id: string): boolean {
    const w = this.workspaces.find((w) => w.id === id)
    return Boolean(w?.runner_online) && this.workspaceRuns(id)
  },
  workspaceRuns(id: string): boolean {
    const w = this.workspaces.find((w) => w.id === id)
    return w?.status === 'running' && !this.isWorkspaceTransitioning(id)
  },
  workspaces: [] as Workspace[],
  loaded: true,
  error: null as string | null,
  activeWorkspace: null as Workspace | null,
  fetchWorkspaces: vi.fn().mockResolvedValue(undefined),
  getWorkspaceTransitionLabel: vi.fn().mockReturnValue(null),
})

const harnessStore = reactive({
  modelInput: '',
  effortInput: '',
  composerDirty: false,
  agentConfigs: [] as unknown[],
  activeSessionId: null as string | null,
  createSession: vi.fn(),
  setComposerModel: vi.fn(),
  setComposerEffort: vi.fn(),
  loadAgentConfigs: vi.fn().mockResolvedValue(undefined),
  agentDefault: vi.fn().mockReturnValue({ model: '', effort: '' }),
  ensureComposerDefaults: vi.fn(),
})

const skillStore = {
  skills: new Array<SelectableSkill>(),
  fetchSkills: vi.fn().mockResolvedValue(undefined),
}

const authStore = {
  user: { email: 'Ada@example.com', first_name: '' },
}

const scheduledTaskStore = {
  create: vi.fn(),
}

const notificationStore = {
  add: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}

vi.mock('@/stores/scheduledTasks', () => ({
  useScheduledTaskStore: () => scheduledTaskStore,
}))

vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => notificationStore,
}))

vi.mock('@/stores/workspaces', () => ({
  useWorkspaceStore: () => workspaceStore,
}))

vi.mock('@/stores/harness', () => ({
  useHarnessStore: () => harnessStore,
}))

vi.mock('@/stores/skills', () => ({
  useSkillStore: () => skillStore,
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => authStore,
}))

const fileExplorerStore = {
  tree: new Array<FileNode>(),
  loadingPaths: new Set<string>(),
  fetchDirectory: vi.fn().mockResolvedValue(undefined),
  findFiles: vi.fn().mockResolvedValue([]),
  reset: vi.fn(),
}

vi.mock('@/stores/fileExplorer', () => ({
  useFileExplorerStore: () => fileExplorerStore,
}))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    getProviderConfig: vi.fn().mockResolvedValue({
      small_model: '',
      small_effort: '',
    }),
  }
})

vi.mock('@/services/providerCatalog', () => ({
  loadProviderModelsCached: vi.fn().mockResolvedValue([]),
}))

vi.mock('@/services/recentModels', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/recentModels')>('@/services/recentModels')
  return {
    ...actual,
    loadRecentModels: () => Promise.resolve([]),
  }
})

vi.mock('@/services/socket', () => ({
  onEvent: vi.fn(() => vi.fn()),
  onReconnect: vi.fn(() => vi.fn()),
  subscribeToWorkspace: vi.fn(() => vi.fn()),
}))

function makeWorkspace(overrides: Partial<Workspace> = {}): Workspace {
  return buildWorkspace({
    id: 'ws-1',
    name: 'Alpha',
    qemu_disk_size_gb: 50,
    last_activity_at: '2026-03-29T10:00:00.000Z',
    created_at: '2026-03-29T10:00:00.000Z',
    updated_at: '2026-03-29T10:00:00.000Z',
    ...overrides,
  })
}

function makeRouter() {
  return createRouter({
    history: createWebHistory(),
    routes: [
      { path: '/', name: 'home', component: { template: '<div />' } },
      {
        path: '/workspaces/:id',
        name: 'workspace-detail',
        component: { template: '<div />' },
      },
    ],
  })
}

const uploadChatFiles = vi.fn<(files: File[]) => Promise<void>>()

/** The composer: emits drafts for the selected harness. */
const composerStub = defineComponent({
  name: 'HarnessChatInput',
  props: {
    selection: { type: Object as PropType<{ harnessId: string }>, required: true },
    run: {
      type: Object as PropType<ComposerRunState>,
      required: true,
    },
  },
  emits: ['update:harnessId', 'send', 'schedule'],
  methods: { chooseMention: vi.fn(), uploadChatFiles },
  template: `
    <div data-testid="chat-home-composer">
      <textarea data-testid="composer-textarea" />
      <button data-testid="select-claude" @click="$emit('update:harnessId', 'claude')" />
      <button data-testid="select-codex" @click="$emit('update:harnessId', 'codex')" />
      <button
        data-testid="send-composer-prompt"
        @click="$emit('send', { prompt: 'hello', mode: 'build', model: '', skillIds: [], effort: '', harnessId: selection.harnessId })"
      />
    </div>
  `,
})

async function mountHome(settle = true) {
  const router = makeRouter()
  await router.push('/')
  await router.isReady()
  const wrapper = mount(ChatHomeView, {
    global: {
      plugins: [router],
      stubs: {
        CreateWorkspaceDialog: { template: '<div />' },
        HarnessChatInput: composerStub,
        HarnessSheetStack: {
          props: ['sheets'],
          template:
            '<div v-if="(sheets ?? []).length" data-testid="composer-sheet-stack">{{ (sheets ?? []).length }}</div>',
        },
        WorkspaceSidePanel: {
          props: ['workspaceId'],
          template: '<div data-testid="workspace-side-panel" />',
        },
        DesktopSurface: { template: '<div data-testid="desktop-surface-stub" />' },
        WorkspaceDesktop: { template: '<div />' },
        EditorTabs: { template: '<div />' },
        WorkspaceEditor: { template: '<div />' },
        ...dropdownMenuStubs,
        DropdownMenuItem: { template: '<button @click="$emit(\'click\')"><slot /></button>' },
        DropdownMenuSeparator: true,
      },
    },
  })
  if (settle) {
    await vi.dynamicImportSettled()
    await flushPromises()
  }
  return { wrapper, router }
}

/** What the composer is told about sending. */
function composerRun(wrapper: Awaited<ReturnType<typeof mountHome>>['wrapper']) {
  return wrapper.getComponent(composerStub).props('run')
}

const HELLO: ComposerDraft = {
  prompt: 'hello',
  mode: 'build',
  model: '',
  skillIds: [],
  effort: '',
  harnessId: 'native',
}

/** Send `draft` from the composer as the user would. */
function sendDraft(
  wrapper: Awaited<ReturnType<typeof mountHome>>['wrapper'],
  draft: ComposerDraft,
) {
  wrapper.findComponent({ name: 'HarnessChatInput' }).vm.$emit('send', draft)
}

/** The server creates the chat, and nothing else was opened meanwhile. */
function created(id: string): void {
  harnessStore.createSession.mockImplementation(() => {
    harnessStore.activeSessionId = id
    return Promise.resolve({ id })
  })
}

describe('ChatHomeView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.unstubAllGlobals()
    vi.clearAllMocks()
    clearComposerTransition()
    removeStored(STORED.lastWorkspace)
    workspaceStore.workspaces = [makeWorkspace()]
    workspaceStore.loaded = true
    workspaceStore.error = null
    workspaceStore.activeWorkspace = null
    harnessStore.activeSessionId = null
    harnessStore.createSession.mockReset()
    scheduledTaskStore.create.mockReset()
    authStore.user = { email: 'Ada@example.com', first_name: '' }
  })

  it('greets by first name, else by the start of the email address', async () => {
    const { wrapper } = await mountHome()
    expect(wrapper.text()).toContain('How can I help, Ada?')
    authStore.user = { email: 'Ada@example.com', first_name: ' Grace ' }
    const { wrapper: named } = await mountHome()
    expect(named.text()).toContain('How can I help, Grace?')
  })

  it('does not subscribe or fetch file listings when the workspaces arrive after unmount', async () => {
    workspaceStore.workspaces = []
    const { wrapper } = await mountHome(false)

    expect(workspaceStore.fetchWorkspaces).toHaveBeenCalledOnce()
    wrapper.unmount()
    workspaceStore.workspaces = [makeWorkspace()]
    await flushPromises()

    expect(vi.mocked(subscribeToWorkspace)).not.toHaveBeenCalled()
    expect(fileExplorerStore.fetchDirectory).not.toHaveBeenCalled()
  })

  it('says why there are no workspaces and picks one once they arrive', async () => {
    workspaceStore.workspaces = []
    workspaceStore.error = 'The server did not answer'
    const { wrapper } = await mountHome()
    // The first-run guide is for a user who has none, not for a server that is away.
    expect(wrapper.find('[data-testid="chat-home-empty"]').exists()).toBe(false)
    expect(composerRun(wrapper)).toMatchObject({
      disabled: true,
      locked: true,
      busyMessage: 'The server did not answer',
    })

    workspaceStore.workspaces = [makeWorkspace()]
    workspaceStore.error = null
    await flushPromises()
    expect(composerRun(wrapper)).toMatchObject({ disabled: false, locked: false, busyMessage: '' })
    expect(vi.mocked(subscribeToWorkspace)).toHaveBeenCalledExactlyOnceWith('ws-1')
  })

  it.each([
    [
      'a free one',
      [{ runner_online: false }, { has_active_session: true }, {}],
      { id: 'ws-3', busyMessage: '' },
    ],
    [
      'one that works, as none is free',
      [{ runner_online: false }, { has_active_session: true }],
      { id: 'ws-2', busyMessage: '' },
    ],
    [
      'the first, as none runs',
      [{ status: 'stopped' }, { runner_online: false }],
      { id: 'ws-1', busyMessage: 'Workspace is not ready — runner offline or stopped' },
    ],
  ] satisfies [string, Partial<Workspace>[], { id: string; busyMessage: string }][])(
    'starts with %s',
    async (_name, workspaces, { id, busyMessage }) => {
      workspaceStore.workspaces = workspaces.map((overrides, index) =>
        makeWorkspace({ id: `ws-${String(index + 1)}`, ...overrides }),
      )
      const { wrapper } = await mountHome()
      expect(wrapper.getComponent(WorkspacePicker).props('modelValue')).toBe(id)
      expect(composerRun(wrapper)).toMatchObject({ busyMessage })
    },
  )

  it('lets the user go on writing while the runner of the workspace is away', async () => {
    const { wrapper } = await mountHome()
    workspaceStore.workspaces = [makeWorkspace({ runner_online: false })]
    await flushPromises()
    expect(composerRun(wrapper)).toMatchObject({ disabled: true, locked: false })
  })

  it('shows a first message the server takes long to answer', async () => {
    const { wrapper } = await mountHome()
    expect(wrapper.find('[data-testid="composer-sheet-stack"]').exists()).toBe(false)
    vi.useFakeTimers()
    try {
      const unsent = useUnsentMessageStore()
      let answer!: () => void
      void unsent.deliver(
        newChatOf('ws-1'),
        { prompt: 'hello' },
        () => new Promise<void>((resolve) => (answer = resolve)),
      )
      const answered = unsent.showWhileSending(newChatOf('ws-1'), { prompt: 'hello' })
      await vi.advanceTimersByTimeAsync(1000)
      expect(wrapper.get('[data-testid="composer-sheet-stack"]').text()).toBe('1')
      expect(composerRun(wrapper)).toMatchObject({ sending: true })

      answer()
      answered()
      await vi.advanceTimersByTimeAsync(0)
      expect(wrapper.find('[data-testid="composer-sheet-stack"]').exists()).toBe(false)
      expect(composerRun(wrapper)).toMatchObject({ sending: false })
    } finally {
      vi.useRealTimers()
    }
  })

  it.each(['native', 'claude', 'codex'] as const)(
    'starts a %s chat and navigates to workspace-detail',
    async (harnessId) => {
      vi.stubGlobal(
        'matchMedia',
        vi.fn(() => ({ matches: true })),
      )
      const { wrapper, router } = await mountHome()
      const pushSpy = vi.spyOn(router, 'push')
      created('session-1')

      if (harnessId !== 'native') {
        await wrapper.get(`[data-testid="select-${harnessId}"]`).trigger('click')
      }
      await wrapper.get('[data-testid="send-composer-prompt"]').trigger('click')
      await flushPromises()

      expect(harnessStore.createSession).toHaveBeenCalledWith({
        workspaceId: 'ws-1',
        prompt: 'hello',
        mode: 'build',
        model: '',
        skillIds: [],
        reasoningEffort: '',
        harnessId,
      })
      expect(pushSpy).toHaveBeenCalledWith({
        name: 'workspace-detail',
        params: { id: 'ws-1' },
        query: { session: 'session-1' },
      })
      wrapper.unmount()
    },
  )

  it('resets the exit animation and does not navigate when the session fails', async () => {
    const { wrapper, router } = await mountHome()
    const pushSpy = vi.spyOn(router, 'push')
    harnessStore.createSession.mockResolvedValue(null)

    sendDraft(wrapper, { ...HELLO, skillIds: ['skill-1'] })
    await flushPromises()

    expect(pushSpy).not.toHaveBeenCalled()
    expect(isComposerTransitionPending()).toBe(false)
    expect(workspaceStore.activeWorkspace).toBeNull()
    expect(wrapper.get('[data-testid="chat-home-hero"]').classes()).not.toContain('opacity-0')
  })

  it('keeps what the user opened while the new chat had no answer', async () => {
    const { wrapper, router } = await mountHome()
    let answer!: (session: { id: string }) => void
    harnessStore.createSession.mockReturnValue(
      new Promise<{ id: string }>((resolve) => (answer = resolve)),
    )
    sendDraft(wrapper, HELLO)
    await flushPromises()
    await router.push('/workspaces/ws-2?session=chat-2')
    harnessStore.activeSessionId = 'chat-2'
    const pushSpy = vi.spyOn(router, 'push')

    answer({ id: 'session-1' })
    await flushPromises()
    expect(pushSpy).not.toHaveBeenCalled()
    expect(isComposerTransitionPending()).toBe(false)
    expect(wrapper.get('[data-testid="chat-home-hero"]').classes()).not.toContain('opacity-0')
  })

  it('lets the user choose another workspace while the new chat has no answer', async () => {
    workspaceStore.workspaces = [makeWorkspace(), makeWorkspace({ id: 'ws-2', name: 'Beta' })]
    const { wrapper, router } = await mountHome()
    const pushSpy = vi.spyOn(router, 'push')
    harnessStore.createSession.mockReturnValue(new Promise(() => undefined))
    sendDraft(wrapper, HELLO)
    await flushPromises()
    expect(wrapper.get('[data-testid="chat-home-hero"]').classes()).toContain('opacity-0')

    wrapper.getComponent(WorkspacePicker).vm.$emit('update:modelValue', 'ws-2')
    await flushPromises()
    expect(wrapper.get('[data-testid="chat-home-hero"]').classes()).not.toContain('opacity-0')
    expect(composerRun(wrapper)).toMatchObject({ disabled: false, locked: false, sending: false })
    sendDraft(wrapper, { ...HELLO, prompt: 'and here' })
    expect(harnessStore.createSession).toHaveBeenLastCalledWith(
      expect.objectContaining({ workspaceId: 'ws-2', prompt: 'and here' }),
    )
    expect(pushSpy).not.toHaveBeenCalled()
    wrapper.unmount()

    // The page comes back with the workspace chosen last.
    const { wrapper: again } = await mountHome()
    expect(again.getComponent(WorkspacePicker).props('modelValue')).toBe('ws-2')
  })

  it('opens the side panel of a running workspace only', async () => {
    const { wrapper } = await mountHome()
    const toggle = wrapper.get('[data-testid="workspace-chat-header-toggle-side-panel"]')
    const sidePanel = useSidePanelStore()
    const before = sidePanel.isOpen

    await toggle.trigger('click')
    expect(sidePanel.isOpen).toBe(!before)
    workspaceStore.workspaces = [makeWorkspace({ status: 'stopped' })]
    await flushPromises()
    expect(toggle.attributes('disabled')).toBeDefined()
  })

  it('goes on with the workspace a new user has just created', async () => {
    workspaceStore.workspaces = []
    const { wrapper } = await mountHome()
    expect(wrapper.find('[data-testid="chat-home-composer"]').exists()).toBe(false)

    workspaceStore.fetchWorkspaces.mockImplementationOnce(() => {
      workspaceStore.workspaces = [makeWorkspace(), makeWorkspace({ id: 'ws-2', name: 'Beta' })]
      return Promise.resolve()
    })
    wrapper.getComponent(CreateWorkspaceDialog).vm.$emit('created', 'ws-2')
    await flushPromises()
    expect(wrapper.getComponent(WorkspacePicker).props('modelValue')).toBe('ws-2')
    expect(composerRun(wrapper)).toMatchObject({ disabled: false, locked: false })
  })

  it('uploads files dropped anywhere on the page once the workspace can take them', async () => {
    const { wrapper } = await mountHome()
    const notes = new File(['notes'], 'notes.txt')
    const dataTransfer = { types: ['Files'], files: [notes], items: [] }
    const page = wrapper.get('[data-testid="chat-home"]')

    workspaceStore.workspaces = [makeWorkspace({ runner_online: false })]
    await page.trigger('drop', { dataTransfer })
    expect(uploadChatFiles).not.toHaveBeenCalled()

    workspaceStore.workspaces = [makeWorkspace()]
    await page.trigger('drop', { dataTransfer })
    expect(uploadChatFiles).toHaveBeenCalledExactlyOnceWith([notes])
  })

  it('stays away when the user leaves during the exit animation', async () => {
    const { wrapper, router } = await mountHome()
    const pushSpy = vi.spyOn(router, 'push')
    created('session-1')
    vi.useFakeTimers()
    try {
      sendDraft(wrapper, HELLO)
      await vi.advanceTimersByTimeAsync(0)
      expect(isComposerTransitionPending()).toBe(true)
      wrapper.unmount()
      await vi.runAllTimersAsync()
    } finally {
      vi.useRealTimers()
    }
    expect(pushSpy).not.toHaveBeenCalled()
    expect(isComposerTransitionPending()).toBe(false)
  })

  it('drops the composer handoff when the navigation to the chat is aborted', async () => {
    const { wrapper, router } = await mountHome()
    router.beforeEach((to) => to.name !== 'workspace-detail')
    created('session-1')
    const pushSpy = vi.spyOn(router, 'push')

    sendDraft(wrapper, HELLO)
    // The navigation starts once the exit animation had its time.
    await vi.waitFor(() => {
      expect(pushSpy).toHaveBeenCalled()
    })
    await flushPromises()

    expect(harnessStore.createSession).toHaveBeenCalledWith({
      workspaceId: 'ws-1',
      prompt: 'hello',
      mode: 'build',
      model: '',
      skillIds: [],
      reasoningEffort: '',
      harnessId: 'native',
    })

    expect(router.currentRoute.value.name).toBe('home')
    expect(isComposerTransitionPending()).toBe(false)
    expect(wrapper.get('[data-testid="chat-home-hero"]').classes()).not.toContain('opacity-0')
    wrapper.unmount()
  })

  it('schedules a new chat as a one-time task and stays home', async () => {
    const { wrapper, router } = await mountHome()
    const pushSpy = vi.spyOn(router, 'push')
    scheduledTaskStore.create.mockResolvedValue({ id: 'task-1' })
    const at = new Date(2026, 10, 19, 9, 0)

    wrapper.findComponent({ name: 'HarnessChatInput' }).vm.$emit(
      'schedule',
      {
        prompt: 'Weekly digest',
        mode: 'build',
        model: 'm',
        skillIds: ['skill-1'],
        effort: 'high',
        harnessId: 'codex',
      },
      at,
    )
    await flushPromises()

    expect(scheduledTaskStore.create).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Weekly digest',
        workspace_id: 'ws-1',
        prompt: 'Weekly digest',
        mode: 'build',
        harness_id: 'codex',
        model: 'm',
        reasoning_effort: 'high',
        skill_ids: ['skill-1'],
        recurrence: 'once',
        run_date: '2026-11-19',
        local_time: '09:00',
        enabled: true,
      }),
    )
    expect(notificationStore.success).toHaveBeenCalledWith(
      'New chat scheduled',
      expect.stringContaining(', '),
    )
    expect(harnessStore.createSession).not.toHaveBeenCalled()
    expect(pushSpy).not.toHaveBeenCalled()
    expect(useUnsentMessageStore().takeBack(newChatOf('ws-1')).text).toBe('')
  })

  it('gives the draft back when the new chat could not be scheduled', async () => {
    const { wrapper } = await mountHome()
    scheduledTaskStore.create.mockRejectedValue(new Error('Quota reached'))

    wrapper.findComponent({ name: 'HarnessChatInput' }).vm.$emit(
      'schedule',
      {
        prompt: 'Weekly digest',
        mode: 'build',
        model: '',
        skillIds: ['skill-1'],
        effort: '',
        harnessId: 'native',
      },
      new Date(),
    )
    await flushPromises()

    expect(notificationStore.error).toHaveBeenCalledWith('Scheduling failed', 'Quota reached')
    expect(useUnsentMessageStore().takeBack(newChatOf('ws-1'))).toMatchObject({
      text: 'Weekly digest',
      skillIds: ['skill-1'],
    })
  })
})
