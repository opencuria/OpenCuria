import { createPinia, setActivePinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, type PropType } from 'vue'

import ChatHomeView from './ChatHomeView.vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { clearComposerTransition, isComposerTransitionPending } from '@/lib/composerTransition'
import { subscribeToWorkspace } from '@/services/socket'
import { dropdownMenuStubs } from '@/components/ui/stubs.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import type { ComposerDraft } from '@/components/chat/composerDraft'
import type { FileNode } from '@/types'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'

const workspaceStore = {
  isWorkspaceTransitioning(id: string): boolean {
    return Boolean(this.workspaces.find((w) => w.id === id)?.active_operation)
  },
  canUseWorkspace(id: string): boolean {
    const w = this.workspaces.find((w) => w.id === id)
    return w?.status === 'running' && w.runner_online && !this.isWorkspaceTransitioning(id)
  },
  workspaces: [] as Workspace[],
  loaded: true,
  activeWorkspace: null as Workspace | null,
  fetchWorkspaces: vi.fn().mockResolvedValue(undefined),
  getWorkspaceTransitionLabel: vi.fn().mockReturnValue(null),
}

const harnessStore = {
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
}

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

/** The composer: emits drafts for the selected harness and records prefills. */
const composerStub = defineComponent({
  name: 'HarnessChatInput',
  props: { selection: { type: Object as PropType<{ harnessId: string }>, required: true } },
  emits: ['update:harnessId', 'send', 'schedule', 'prefill'],
  methods: {
    chooseMention: vi.fn(),
    setPrompt(text: string, options?: { append?: boolean; skillIds?: string[] }) {
      this.$emit('prefill', text, options)
    },
  },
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

describe('ChatHomeView', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.unstubAllGlobals()
    vi.clearAllMocks()
    clearComposerTransition()
    workspaceStore.workspaces = [makeWorkspace()]
    workspaceStore.loaded = true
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

  it('does not subscribe or fetch file listings when workspace loading resolves after unmount', async () => {
    let resolveWorkspaces!: () => void
    workspaceStore.workspaces = []
    workspaceStore.fetchWorkspaces.mockImplementationOnce(
      () => new Promise<void>((resolve) => (resolveWorkspaces = resolve)),
    )
    const { wrapper } = await mountHome(false)

    expect(workspaceStore.fetchWorkspaces).toHaveBeenCalledOnce()
    wrapper.unmount()
    resolveWorkspaces()
    await flushPromises()

    expect(vi.mocked(subscribeToWorkspace)).not.toHaveBeenCalled()
    expect(fileExplorerStore.fetchDirectory).not.toHaveBeenCalled()
    expect(skillStore.fetchSkills).not.toHaveBeenCalled()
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
      harnessStore.createSession.mockResolvedValue({ id: 'session-1' })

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
    // The composer cleared itself on send: the draft must come back.
    expect(wrapper.findComponent({ name: 'HarnessChatInput' }).emitted('prefill')).toEqual([
      ['hello', { append: true, skillIds: ['skill-1'] }],
    ])
  })

  it('drops the composer handoff when the navigation to the chat is aborted', async () => {
    const { wrapper, router } = await mountHome()
    router.beforeEach((to) => to.name !== 'workspace-detail')
    harnessStore.createSession.mockResolvedValue({ id: 'session-1' })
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
    expect(wrapper.findComponent({ name: 'HarnessChatInput' }).emitted('prefill')).toBeUndefined()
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
    expect(wrapper.findComponent({ name: 'HarnessChatInput' }).emitted('prefill')).toEqual([
      ['Weekly digest', { append: true, skillIds: ['skill-1'] }],
    ])
  })
})
