import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'

import HarnessChatPanel from './HarnessChatPanel.vue'
import ComposerStopButton from './composer/ComposerStopButton.vue'
import { useHarnessStore } from '@/stores/harness'
import {
  listHarnessParts,
  listHarnessSessions,
  markHarnessSessionRead,
} from '@/services/harness.api'
import { clearComposerTransition } from '@/lib/composerTransition'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { emptyTimeline } from '@/stores/harness.fixtures'
import { HarnessChatInputStub, makeSession, stubs } from './HarnessChatPanel.fixtures'
import { present } from '@/components/queries.fixtures'

enableAutoUnmount(afterEach)

vi.mock('@/services/socket', () => ({
  subscribeToWorkspace: vi.fn(() => () => undefined),
  unsubscribeFromWorkspace: vi.fn(),
  onEvent: vi.fn(() => () => undefined),
  onReconnect: vi.fn(() => () => undefined),
}))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    listHarnessSessions: vi.fn().mockResolvedValue([]),
    listHarnessParts: vi.fn().mockResolvedValue({ session: {}, messages: [] }),
    listHarnessTodos: vi.fn().mockResolvedValue([]),
    getProviderConfig: vi.fn().mockResolvedValue({
      small_model: 'model-small',
      small_effort: '',
    }),
    listEngineModels: vi.fn().mockResolvedValue([]),
    listRecentModels: vi.fn().mockResolvedValue([]),
    saveRecentModel: vi.fn(),
    markHarnessSessionRead: vi.fn().mockResolvedValue(undefined),
    dismissHarnessNotice: vi.fn().mockResolvedValue(undefined),
  }
})

vi.mock('@/stores/skills', () => ({
  useSkillStore: () => ({
    skills: [],
    fetchSkills: vi.fn().mockResolvedValue(undefined),
  }),
}))

describe('HarnessChatPanel route navigation', () => {
  let router: ReturnType<typeof createRouter>
  let wrapper: VueWrapper | undefined
  const secondSession = makeSession({ id: 'session-second', title: 'Second chat', mode: 'plan' })

  beforeEach(async () => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(listHarnessSessions).mockReset().mockResolvedValue([])
    clearComposerTransition()
    router = createRouter({
      history: createWebHistory(),
      routes: [{ path: '/workspaces/:id', component: { template: '<div />' } }],
    })
    await router.push('/workspaces/ws-1?session=session-root')
    vi.mocked(listHarnessParts).mockImplementation((sessionId) =>
      Promise.resolve({
        ...emptyTimeline,
        session: makeSession({ id: sessionId }),
        messages: [
          {
            id: `message-${sessionId}`,
            session_id: sessionId,
            role: 'user',
            content: `Transcript ${sessionId}`,
            parts: [],
          },
        ],
      }),
    )
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = undefined
    vi.mocked(listHarnessParts).mockResolvedValue({
      ...emptyTimeline,
      session: makeSession(),
      messages: [],
    })
  })

  async function openChat(sessions = [makeSession()]): Promise<void> {
    vi.mocked(listHarnessSessions).mockResolvedValueOnce(sessions)
    wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    expect(useHarnessStore().activeSessionId).toBe('session-root')
  }

  it('switches loaded chats and their transcripts when only the session query changes', async () => {
    await openChat([makeSession(), secondSession])
    await router.push('/workspaces/ws-1?session=session-second')
    await flushPromises()

    const store = useHarnessStore()
    expect(store.activeSessionId).toBe('session-second')
    expect(store.viewingSessionId).toBe('session-second')
    expect(store.activeMessages[0]?.content).toBe('Transcript session-second')
    expect(present(wrapper).findComponent(HarnessChatInputStub).props('selection')).toMatchObject({
      mode: 'plan',
    })
    expect(listHarnessSessions).toHaveBeenCalledTimes(1)

    router.back()
    await vi.waitFor(() => {
      expect(store.activeSessionId).toBe('session-root')
    })
    expect(store.activeMessages[0]?.content).toBe('Transcript session-root')
    router.forward()
    await vi.waitFor(() => {
      expect(store.activeSessionId).toBe('session-second')
    })
  })

  it('marks a run that finished in a hidden tab read once the tab is visible', async () => {
    let visibility: DocumentVisibilityState = 'visible'
    const visibilityState = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockImplementation(() => visibility)
    try {
      await openChat([makeSession({ status: 'busy' })])
      visibility = 'hidden'
      useHarnessStore().handleSessionStatus('session-root', 'idle')
      await flushPromises()
      expect(markHarnessSessionRead).not.toHaveBeenCalled()
      expect(useHarnessStore().activeSession?.unread).toBe(true)

      visibility = 'visible'
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.waitFor(() => {
        expect(markHarnessSessionRead).toHaveBeenCalledWith('session-root')
      })
      expect(markHarnessSessionRead).toHaveBeenCalledTimes(1)
    } finally {
      visibilityState.mockRestore()
    }
  })

  it('refreshes sessions to open a chat created since the workspace was loaded', async () => {
    await openChat()
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([makeSession(), secondSession])

    await router.push('/workspaces/ws-1?session=session-second')
    await flushPromises()

    const store = useHarnessStore()
    expect(store.activeSessionId).toBe('session-second')
    expect(store.viewingSessionId).toBe('session-second')
    expect(store.activeMessages[0]?.content).toBe('Transcript session-second')
    expect(present(wrapper).findComponent(HarnessChatInputStub).props('selection')).toMatchObject({
      mode: 'plan',
    })
    expect(listHarnessSessions).toHaveBeenCalledTimes(2)
  })

  it('does not load an unavailable session after refreshing the workspace session list', async () => {
    await openChat()
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([makeSession()])

    await router.push('/workspaces/ws-1?session=unavailable')
    await flushPromises()

    expect(listHarnessSessions).toHaveBeenCalledTimes(2)
    expect(useHarnessStore().activeSessionId).toBe('session-root')
    expect(listHarnessParts).not.toHaveBeenCalledWith('unavailable')
  })

  it('preserves the current chat when refreshing sessions fails', async () => {
    await openChat()
    vi.mocked(listHarnessSessions).mockRejectedValueOnce(new Error('Session access denied'))

    await router.push('/workspaces/ws-1?session=session-second')
    await flushPromises()

    expect(useHarnessStore().error).toBe('Session access denied')
    expect(useHarnessStore().activeSessionId).toBe('session-root')
    expect(useHarnessStore().activeMessages[0]?.content).toBe('Transcript session-root')
  })

  it('keeps the latest selection when navigation races a session refresh', async () => {
    await openChat()
    let resolve!: (sessions: HarnessSession[]) => void
    vi.mocked(listHarnessSessions).mockReturnValueOnce(
      new Promise((done) => {
        resolve = done
      }),
    )

    await router.push('/workspaces/ws-1?session=session-second')
    await router.push('/workspaces/ws-1?session=session-root')
    resolve([makeSession(), secondSession])
    await flushPromises()

    expect(useHarnessStore().activeSessionId).toBe('session-root')
    expect(router.currentRoute.value.query['session']).toBe('session-root')
  })
})

describe('HarnessChatPanel', () => {
  const router = createRouter({
    history: createWebHistory(),
    routes: [{ path: '/workspaces/:id', component: { template: '<div />' } }],
  })

  beforeEach(async () => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    clearComposerTransition()
    await router.push('/workspaces/ws-1')
    await router.isReady()
  })

  it('forwards a selected engine and its skill ids when creating a session', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    const store = useHarnessStore()
    const create = vi
      .spyOn(store, 'createSession')
      .mockResolvedValue(makeSession({ harness_id: 'claude' }))
    const input = wrapper.findComponent(HarnessChatInputStub)
    input.vm.$emit('update:harnessId', 'claude')
    input.vm.$emit('send', {
      prompt: 'prompt',
      mode: 'plan',
      model: 'opus',
      skillIds: ['skill-1'],
      effort: 'low',
      harnessId: 'claude',
    })
    await flushPromises()

    expect(create).toHaveBeenCalledWith(
      'ws-1',
      'prompt',
      'plan',
      'opus',
      ['skill-1'],
      'low',
      'claude',
    )
  })

  it('hydrates a Claude session fetched on load before native composer defaults can replace it', async () => {
    const listSessions = vi.mocked(listHarnessSessions)
    listSessions.mockResolvedValueOnce([
      makeSession({
        harness_id: 'claude',
        mode: 'plan',
        model: 'opus',
        reasoning_effort: 'low',
      }),
    ])
    await router.push('/workspaces/ws-1?session=session-root')
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    const input = wrapper.findComponent(HarnessChatInputStub)
    expect(input.props('session')).toMatchObject({ engineLocked: true })
    expect(input.props('selection')).toMatchObject({
      harnessId: 'claude',
      mode: 'plan',
      model: 'opus',
      effort: 'low',
    })
    expect(listSessions).toHaveBeenCalledTimes(1)

    const session = present(useHarnessStore().activeSession)
    session.status = 'busy'
    await wrapper.vm.$nextTick()
    expect(listSessions).toHaveBeenCalledTimes(1)
    expect(useHarnessStore().modelInput).toBe('opus')
  })

  it('keeps follow-up messages on their loaded session engine', async () => {
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([makeSession({ harness_id: 'claude' })])
    await router.push('/workspaces/ws-1?session=session-root')
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    const store = useHarnessStore()
    const send = vi.spyOn(store, 'sendMessage').mockResolvedValue(true)
    const create = vi.spyOn(store, 'createSession')
    wrapper.findComponent(HarnessChatInputStub).vm.$emit('send', {
      prompt: 'follow up',
      mode: 'plan',
      model: 'sonnet',
      skillIds: ['skill-1'],
      effort: 'high',
      harnessId: 'native',
    })
    await flushPromises()

    expect(send).toHaveBeenCalledWith('session-root', 'follow up', {
      mode: 'plan',
      model: 'sonnet',
      skillIds: ['skill-1'],
      reasoningEffort: 'high',
    })
    expect(create).not.toHaveBeenCalled()
    expect(wrapper.findComponent(HarnessChatInputStub).emitted('prefill')).toBeUndefined()
  })

  it('puts the draft back into the composer when a follow-up send failed', async () => {
    vi.mocked(listHarnessSessions).mockResolvedValueOnce([makeSession()])
    await router.push('/workspaces/ws-1?session=session-root')
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    vi.spyOn(useHarnessStore(), 'sendMessage').mockResolvedValue(false)
    const input = wrapper.findComponent(HarnessChatInputStub)

    input.vm.$emit('send', {
      prompt: 'Refactor auth',
      mode: 'build',
      model: 'm',
      skillIds: ['skill-1'],
      effort: '',
      harnessId: 'native',
    })
    await flushPromises()

    expect(input.emitted('prefill')).toEqual([
      ['Refactor auth', { append: true, skillIds: ['skill-1'] }],
    ])
  })

  it('puts the draft back into the composer when creating the chat failed', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    vi.spyOn(useHarnessStore(), 'createSession').mockResolvedValue(null)
    const input = wrapper.findComponent(HarnessChatInputStub)

    input.vm.$emit('send', {
      prompt: 'New chat prompt',
      mode: 'build',
      model: 'm',
      skillIds: [],
      effort: '',
      harnessId: 'native',
    })
    await flushPromises()

    expect(input.emitted('prefill')).toEqual([['New chat prompt', { append: true, skillIds: [] }]])
  })

  it('hides the input when viewing a subagent session', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [
      makeSession(),
      makeSession({
        id: 'session-child',
        parent_id: 'session-root',
        title: 'subtask',
        agent_name: 'explore',
      }),
    ]
    store.setActiveSession('session-child')
    await wrapper.vm.$nextTick()

    expect(wrapper.findComponent(HarnessChatInputStub).exists()).toBe(false)
  })

  it('shows stop for a busy subagent and aborts that session', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [
      makeSession({ status: 'busy' }),
      makeSession({
        id: 'session-child',
        parent_id: 'session-root',
        title: 'subtask',
        agent_name: 'explore',
        status: 'busy',
      }),
    ]
    store.setActiveSession('session-child')
    await wrapper.vm.$nextTick()

    // A subagent transcript offers only Stop, without a composer.
    expect(wrapper.findComponent(HarnessChatInputStub).exists()).toBe(false)
    const stopButton = wrapper.findComponent(ComposerStopButton)
    expect(stopButton.props('canStop')).toBe(true)
    store.stoppingSessionIds = ['session-child']
    await wrapper.vm.$nextTick()
    expect(stopButton.props('stopping')).toBe(true)
    expect(stopButton.props('canStop')).toBe(false)
    const stop = vi.spyOn(store, 'abortSession').mockResolvedValue([])
    stopButton.vm.$emit('stop')
    await flushPromises()
    expect(stop).toHaveBeenCalledWith('session-child')

    store.setActiveSession('session-root')
    await wrapper.vm.$nextTick()
    const rootInput = wrapper.findComponent(HarnessChatInputStub)
    expect(rootInput.props('run')).toMatchObject({ stopping: false, stoppable: true })
    rootInput.vm.$emit('stop')
    await flushPromises()
    expect(stop).toHaveBeenCalledWith('session-root')
  })

  it('marks an idle session read when it becomes the active viewing chat', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession({ unread: true })]
    store.setActiveSession('session-root')
    await flushPromises()

    expect(store.viewingSessionId).toBe('session-root')
    expect(vi.mocked(markHarnessSessionRead)).toHaveBeenCalledWith('session-root')
    expect(store.sessions[0]?.unread).toBe(false)
    wrapper.unmount()
    expect(store.viewingSessionId).toBeNull()
  })

  it('syncs the session query so a subtask click is not snapped back', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [
      makeSession(),
      makeSession({
        id: 'session-child',
        parent_id: 'session-root',
        title: 'Computer use',
        agent_name: 'computeruse',
      }),
    ]
    store.setActiveSession('session-root')
    await flushPromises()
    expect(router.currentRoute.value.query['session']).toBe('session-root')

    store.setActiveSession('session-child')
    await flushPromises()
    expect(router.currentRoute.value.query['session']).toBe('session-child')

    store.sessions = [...store.sessions]
    await wrapper.vm.$nextTick()
    expect(store.activeSessionId).toBe('session-child')
    expect(router.currentRoute.value.query['session']).toBe('session-child')
  })

  it('opens a subtask immediately even if that session is not listed yet', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession()]
    store.setActiveSession('session-root')
    await flushPromises()

    wrapper
      .findComponent({ name: 'HarnessChatContainer' })
      .vm.$emit('open-subtask', 'session-child')
    await flushPromises()
    expect(store.activeSessionId).toBe('session-child')
  })

  it('keeps unread history viewable but blocks mutations when the workspace cannot prompt', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()
    const store = useHarnessStore()
    store.sessions = [makeSession({ unread: true })]
    store.setActiveSession('session-root')
    await flushPromises()
    await wrapper.setProps({ canPrompt: false })
    expect(vi.mocked(markHarnessSessionRead)).toHaveBeenCalledWith('session-root')
    const container = wrapper.findComponent({ name: 'HarnessChatContainer' })
    const input = wrapper.findComponent(HarnessChatInputStub)
    const stack = wrapper.findComponent({ name: 'HarnessSheetStack' })
    expect(container.props('disabled')).toBe(true)
    expect(input.props('run')).toMatchObject({ disabled: true })
    expect(stack.props('permissionResolving')).toBe(true)
    expect(stack.props('questionSubmitting')).toBe(true)
    const edit = vi.spyOn(store, 'editMessage').mockResolvedValue(undefined)
    const fork = vi.spyOn(store, 'forkSession').mockResolvedValue(null)
    const send = vi.spyOn(store, 'sendMessage').mockResolvedValue(true)
    const stop = vi.spyOn(store, 'abortSession').mockResolvedValue([])
    container.vm.$emit('edit', 'user-1', 'edited')
    container.vm.$emit('fork', 'user-1')
    input.vm.$emit('send', {
      prompt: 'blocked',
      mode: 'build',
      model: 'm',
      skillIds: [],
      effort: '',
      harnessId: 'native',
    })
    input.vm.$emit('stop')
    await flushPromises()
    for (const action of [edit, fork, send, stop]) expect(action).not.toHaveBeenCalled()
    await wrapper.setProps({ canPrompt: true })
    expect(container.props('disabled')).toBe(false)
    expect(input.props('run')).toMatchObject({ disabled: false })
    wrapper.unmount()
  })

  it('stops a busy session before rerunning an edit and restores queued steers', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.setActiveSession('session-root')
    await flushPromises()
    const calls: string[] = []
    const abort = vi.spyOn(store, 'abortSession').mockImplementation(() => {
      calls.push('abort')
      store.sessions = [makeSession({ status: 'idle' })]
      return Promise.resolve(['queued steer'])
    })
    const edit = vi.spyOn(store, 'editMessage').mockImplementation(() => {
      calls.push('edit')
      return Promise.resolve()
    })

    wrapper
      .findComponent({ name: 'HarnessChatContainer' })
      .vm.$emit('edit', 'user-1', 'same prompt', { model: 'm', effort: '' })
    await flushPromises()

    expect(abort).toHaveBeenCalledWith('session-root')
    expect(edit).toHaveBeenCalledWith('session-root', 'user-1', 'same prompt', {
      model: 'm',
      reasoningEffort: '',
    })
    expect(calls).toEqual(['abort', 'edit'])
    const input = wrapper.findComponent(HarnessChatInputStub)
    expect(input.emitted('prefill')).toEqual([['queued steer', { append: true }]])
  })

  it('does not rerun an edit when stopping the busy session failed', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: { workspaceId: 'ws-1', canPrompt: true },
      global: { plugins: [router], stubs },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.setActiveSession('session-root')
    await flushPromises()
    const abort = vi.spyOn(store, 'abortSession').mockResolvedValue([])
    const edit = vi.spyOn(store, 'editMessage').mockResolvedValue(undefined)

    wrapper
      .findComponent({ name: 'HarnessChatContainer' })
      .vm.$emit('edit', 'user-1', 'edited', { model: 'm', effort: '' })
    await flushPromises()

    expect(abort).toHaveBeenCalledWith('session-root')
    expect(edit).not.toHaveBeenCalled()
  })

  it('forks after an answer and clears the composer without auto-send', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'idle' })]
    store.setActiveSession('session-root')
    await flushPromises()
    const forked = makeSession({ id: 'session-fork', title: 'root (fork #1)' })
    const spy = vi.spyOn(store, 'forkSession').mockResolvedValue(forked)
    const sendSpy = vi.spyOn(store, 'sendMessage')

    wrapper.findComponent({ name: 'HarnessChatContainer' }).vm.$emit('fork', 'answer-1')
    await flushPromises()

    expect(spy).toHaveBeenCalledWith('session-root', 'answer-1')
    // Panel must not send a follow-up prompt after forking (no auto-send).
    expect(sendSpy).not.toHaveBeenCalled()
    const input = wrapper.findComponent(HarnessChatInputStub)
    expect(input.emitted('prefill')).toEqual([['']])
  })

  it('ignores edit/fork events from subagent sessions', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [
      makeSession(),
      makeSession({
        id: 'session-child',
        parent_id: 'session-root',
        title: 'subtask',
        agent_name: 'explore',
      }),
    ]
    store.setActiveSession('session-child')
    await flushPromises()
    const editSpy = vi.spyOn(store, 'editMessage').mockResolvedValue(undefined)
    const forkSpy = vi.spyOn(store, 'forkSession').mockResolvedValue(null)

    const container = wrapper.findComponent({ name: 'HarnessChatContainer' })
    expect(container.props('disabled')).toBe(true)
    container.vm.$emit('edit', 'user-1', 'edited')
    container.vm.$emit('fork', 'user-1')
    await flushPromises()

    expect(editSpy).not.toHaveBeenCalled()
    expect(forkSpy).not.toHaveBeenCalled()
  })

  it('routes the live turn by message id so the fresh empty turn streams (not the previous answer)', async () => {
    const wrapper = mount(HarnessChatPanel, {
      props: {
        workspaceId: 'ws-1',
        canPrompt: true,
      },
      global: {
        plugins: [router],
        stubs,
      },
    })
    await flushPromises()

    const store = useHarnessStore()
    store.sessions = [makeSession({ status: 'busy' })]
    store.setActiveSession('session-root')
    store.messagesBySession['session-root'] = [
      {
        id: 'user-1',
        session_id: 'session-root',
        role: 'user',
        content: 'first',
        parts: [],
      },
      {
        id: 'assistant-old',
        session_id: 'session-root',
        role: 'assistant',
        content: 'previous reply',
        parts: [],
        completed_at: '2026-03-29T10:00:01.000Z',
      },
      {
        id: 'user-2',
        session_id: 'session-root',
        role: 'user',
        content: 'follow up',
        parts: [],
      },
      {
        id: 'assistant-fresh',
        session_id: 'session-root',
        role: 'assistant',
        content: '',
        parts: [],
      },
    ]
    await wrapper.vm.$nextTick()

    const container = wrapper.findComponent({ name: 'HarnessChatContainer' })
    expect(container.props('streamingMessageId')).toBe('assistant-fresh')
  })
})
