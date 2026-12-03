import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'

import HarnessChatPanel from './HarnessChatPanel.vue'
import { useHarnessStore } from '@/stores/harness'
import { useNotificationStore } from '@/stores/notifications'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { listHarnessSessions } from '@/services/harness.api'
import { onEvent } from '@/services/socket'
import { clearComposerTransition } from '@/lib/composerTransition'
import type { HarnessScheduledMessage, HarnessSession } from '@opencuria/chat-core/harness'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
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

describe('HarnessChatPanel queues', () => {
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

  describe('steering a running session', () => {
    async function mountBusyRoot() {
      const wrapper = mount(HarnessChatPanel, {
        props: { workspaceId: 'ws-1', canPrompt: true },
        global: { plugins: [router], stubs },
      })
      await flushPromises()
      const store = useHarnessStore()
      store.sessions = [makeSession({ status: 'busy' })]
      store.setActiveSession('session-root')
      await flushPromises()
      return { wrapper, store, input: wrapper.findComponent(HarnessChatInputStub) }
    }

    function makeSteer(id: string, content = `Steer ${id}`) {
      return { id, content, created_at: '2026-10-16T10:00:00Z' }
    }

    function socketHandlers(): Record<string, (data: unknown) => void> {
      const handlers: Record<string, (data: unknown) => void> = {}
      vi.mocked(onEvent).mockImplementation(((event: string, handler: (data: unknown) => void) => {
        handlers[event] = handler
        return () => undefined
      }) as unknown as typeof onEvent)
      return handlers
    }

    it('sends a busy-session message as a steer, never as a new turn', async () => {
      const { store, input } = await mountBusyRoot()
      const steer = vi.spyOn(store, 'steerSession').mockResolvedValue(true)
      const send = vi.spyOn(store, 'sendMessage').mockResolvedValue(true)

      input.vm.$emit('send', {
        prompt: 'Use pnpm',
        mode: 'build',
        model: 'm',
        skillIds: ['skill-1'],
        effort: 'high',
        harnessId: 'native',
      })
      await flushPromises()

      expect(steer).toHaveBeenCalledWith('session-root', 'Use pnpm', {
        mode: 'build',
        model: 'm',
        skillIds: ['skill-1'],
        reasoningEffort: 'high',
      })
      expect(send).not.toHaveBeenCalled()
      expect(input.emitted('prefill')).toBeUndefined()
    })

    it('puts the text back into the composer when the steer failed', async () => {
      const { store, input } = await mountBusyRoot()
      vi.spyOn(store, 'steerSession').mockResolvedValue(false)

      input.vm.$emit('send', {
        prompt: 'Use pnpm',
        mode: 'build',
        model: 'm',
        skillIds: [],
        effort: '',
        harnessId: 'native',
      })
      await flushPromises()

      expect(input.emitted('prefill')).toEqual([['Use pnpm', { append: true, skillIds: [] }]])
    })

    it('does not restore into another session after the user switched away', async () => {
      const { store, input } = await mountBusyRoot()
      let resolveSteer: (accepted: boolean) => void = () => undefined
      vi.spyOn(store, 'steerSession').mockReturnValue(
        new Promise((resolve) => (resolveSteer = resolve)),
      )
      store.sessions = [...store.sessions, makeSession({ id: 'other', status: 'idle' })]

      input.vm.$emit('send', {
        prompt: 'Use pnpm',
        mode: 'build',
        model: 'm',
        skillIds: [],
        effort: '',
        harnessId: 'native',
      })
      await flushPromises()
      store.setActiveSession('other')
      await flushPromises()
      resolveSteer(false)
      await flushPromises()

      expect(input.emitted('prefill')).toBeUndefined()
    })

    it('restores queued messages into the composer after stopping', async () => {
      const { store, input } = await mountBusyRoot()
      const abort = vi.spyOn(store, 'abortSession').mockResolvedValue(['first', 'second'])

      input.vm.$emit('stop')
      await flushPromises()

      expect(abort).toHaveBeenCalledWith('session-root')
      expect(input.emitted('prefill')).toEqual([['first\n\nsecond', { append: true }]])
    })

    it('does not touch the composer when the steer was already delivered', async () => {
      const { wrapper, store, input } = await mountBusyRoot()
      vi.spyOn(store, 'withdrawSteer').mockResolvedValue(null)

      wrapper.findComponent({ name: 'HarnessSheetStack' }).vm.$emit('withdraw-steer', 'a')
      await flushPromises()

      expect(input.emitted('prefill')).toBeUndefined()
    })

    it('applies queue snapshots from the workspace socket and ignores other workspaces', async () => {
      const handlers = socketHandlers()
      const { store } = await mountBusyRoot()

      present(handlers['harness.steer_queue'])({
        workspace_id: 'ws-other',
        session_id: 'session-root',
        steers: [makeSteer('nope')],
      })
      expect(store.activeQueuedSteers).toEqual([])

      present(handlers['harness.steer_queue'])({
        workspace_id: 'ws-1',
        session_id: 'session-root',
        steers: [makeSteer('a'), makeSteer('b')],
      })
      expect(store.activeQueuedSteers.map((steer) => steer.id)).toEqual(['a', 'b'])

      present(handlers['harness.steer_queue'])({
        workspace_id: 'ws-1',
        session_id: 'session-root',
        steers: [],
      })
      expect(store.activeQueuedSteers).toEqual([])
    })
  })

  describe('send later', () => {
    /** Local wall-clock time, so the task fields do not depend on the zone. */
    const at = new Date(2026, 10, 19, 9, 0)

    function makeScheduled(
      id: string,
      overrides: Partial<HarnessScheduledMessage> = {},
    ): HarnessScheduledMessage {
      return {
        id,
        session_id: 'session-root',
        content: `Later ${id}`,
        send_at: at.toISOString(),
        status: 'pending',
        error: '',
        skill_ids: [],
        created_at: '2026-11-16T10:00:00Z',
        ...overrides,
      }
    }

    async function mountPanel(sessions: HarnessSession[] = []) {
      vi.mocked(listHarnessSessions).mockResolvedValueOnce(sessions)
      if (sessions.length) await router.push('/workspaces/ws-1?session=session-root')
      const wrapper = mount(HarnessChatPanel, {
        props: { workspaceId: 'ws-1', canPrompt: true },
        global: { plugins: [router], stubs },
      })
      await flushPromises()
      return {
        wrapper,
        store: useHarnessStore(),
        input: wrapper.findComponent(HarnessChatInputStub),
        stack: () => wrapper.findComponent({ name: 'HarnessSheetStack' }),
      }
    }

    it('schedules a message with the run options in the open chat', async () => {
      const { store, input } = await mountPanel([makeSession()])
      const schedule = vi.spyOn(store, 'scheduleMessage').mockResolvedValue(true)
      const send = vi.spyOn(store, 'sendMessage')

      input.vm.$emit(
        'schedule',
        {
          prompt: 'Check CI',
          mode: 'plan',
          model: 'm',
          skillIds: ['skill-1'],
          effort: 'high',
          harnessId: 'native',
        },
        at,
      )
      await flushPromises()

      expect(schedule).toHaveBeenCalledWith('session-root', 'Check CI', at, {
        mode: 'plan',
        model: 'm',
        skillIds: ['skill-1'],
        reasoningEffort: 'high',
      })
      expect(send).not.toHaveBeenCalled()
      expect(input.emitted('prefill')).toBeUndefined()
    })

    it('gives the draft back when scheduling failed', async () => {
      const { store, input } = await mountPanel([makeSession()])
      vi.spyOn(store, 'scheduleMessage').mockResolvedValue(false)

      input.vm.$emit(
        'schedule',
        {
          prompt: 'Check CI',
          mode: 'build',
          model: 'm',
          skillIds: ['skill-1'],
          effort: '',
          harnessId: 'native',
        },
        at,
      )
      await flushPromises()

      expect(input.emitted('prefill')).toEqual([
        ['Check CI', { append: true, skillIds: ['skill-1'] }],
      ])
    })

    it('turns a new chat into a one-time scheduled task', async () => {
      const { store, input } = await mountPanel()
      const create = vi
        .spyOn(useScheduledTaskStore(), 'create')
        .mockResolvedValue({ id: 'task-1' } as ScheduledTask)
      const success = vi.spyOn(useNotificationStore(), 'success')
      const createSession = vi.spyOn(store, 'createSession')

      input.vm.$emit(
        'schedule',
        {
          prompt: 'Nightly review\nCheck the open pull requests',
          mode: 'plan',
          model: 'opus',
          skillIds: ['skill-1'],
          effort: 'low',
          harnessId: 'claude',
        },
        at,
      )
      await flushPromises()

      expect(create).toHaveBeenCalledWith({
        name: 'Nightly review',
        workspace_id: 'ws-1',
        prompt: 'Nightly review\nCheck the open pull requests',
        mode: 'plan',
        harness_id: 'claude',
        model: 'opus',
        reasoning_effort: 'low',
        skill_ids: ['skill-1'],
        recurrence: 'once',
        weekdays: [],
        run_date: '2026-11-19',
        local_time: '09:00',
        timezone_name: Intl.DateTimeFormat().resolvedOptions().timeZone,
        enabled: true,
      })
      expect(success).toHaveBeenCalledWith('New chat scheduled', expect.stringContaining(', '))
      expect(createSession).not.toHaveBeenCalled()
      expect(input.emitted('prefill')).toBeUndefined()
    })

    it('sends now, reschedules and withdraws scheduled messages from the queue sheet', async () => {
      const { store, input, stack } = await mountPanel([makeSession()])
      const sendNow = vi.spyOn(store, 'sendScheduledMessageNow').mockResolvedValue(true)
      const reschedule = vi.spyOn(store, 'rescheduleMessage').mockResolvedValue(true)
      const withdraw = vi
        .spyOn(store, 'withdrawScheduledMessage')
        .mockResolvedValueOnce({ content: 'Check CI', skillIds: ['skill-1'] })
        .mockResolvedValueOnce(null)

      stack().vm.$emit('send-scheduled', 'a')
      stack().vm.$emit('reschedule-scheduled', 'b', at)
      stack().vm.$emit('withdraw-scheduled', 'c')
      await flushPromises()
      stack().vm.$emit('withdraw-scheduled', 'd')
      await flushPromises()

      expect(sendNow).toHaveBeenCalledWith('session-root', 'a')
      expect(reschedule).toHaveBeenCalledWith('session-root', 'b', at)
      expect(withdraw).toHaveBeenCalledWith('session-root', 'c')
      // Only the withdrawn text comes back; a message sent meanwhile leaves the composer alone.
      expect(input.emitted('prefill')).toEqual([
        ['Check CI', { append: true, focus: true, skillIds: ['skill-1'] }],
      ])
    })

    it('applies scheduled-message snapshots from the workspace socket only', async () => {
      const handlers: Record<string, (data: unknown) => void> = {}
      vi.mocked(onEvent).mockImplementation(((event: string, handler: (data: unknown) => void) => {
        handlers[event] = handler
        return () => undefined
      }) as unknown as typeof onEvent)
      const { store } = await mountPanel([makeSession()])

      present(handlers['harness.scheduled_messages'])({
        workspace_id: 'ws-other',
        session_id: 'session-root',
        messages: [makeScheduled('nope')],
      })
      expect(store.activeScheduledMessages).toEqual([])

      present(handlers['harness.scheduled_messages'])({
        workspace_id: 'ws-1',
        session_id: 'session-root',
        messages: [makeScheduled('a', { status: 'sending' })],
      })
      expect(store.activeScheduledMessages).toEqual([makeScheduled('a', { status: 'sending' })])

      present(handlers['harness.scheduled_messages'])({
        workspace_id: 'ws-1',
        session_id: 'session-root',
        messages: [],
      })
      expect(store.activeScheduledMessages).toEqual([])
    })
  })
})
