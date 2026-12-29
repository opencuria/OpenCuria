import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'

import HarnessChatPanel from './HarnessChatPanel.vue'
import { useHarnessStore } from '@/stores/harness'
import { useNotificationStore } from '@/stores/notifications'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { listHarnessSessions, steerHarnessSession } from '@/services/harness.api'
import { onEvent } from '@/services/socket'
import { clearComposerTransition } from '@/lib/composerTransition'
import type { HarnessScheduledMessage, HarnessSession } from '@opencuria/chat-core/harness'
import type { ScheduledTask } from '@opencuria/chat-core/scheduledTasks'
import type { ServerEvents } from '@opencuria/chat-core/generated/realtimeFrontend'
import { HarnessChatInputStub, makeSession, stubs } from './HarnessChatPanel.fixtures'
import { present } from '@/components/queries.fixtures'

enableAutoUnmount(afterEach)

const USE_PNPM = {
  prompt: 'Use pnpm',
  mode: 'build' as const,
  model: 'm',
  skillIds: [],
  effort: '',
  harnessId: 'native' as const,
}

type SocketHandlers = { [E in keyof ServerEvents]?: (data: ServerEvents[E]) => void }

/** Record the workspace socket handlers the panel registers, by event. */
function socketHandlers(): SocketHandlers {
  const handlers: SocketHandlers = {}
  vi.mocked(onEvent).mockImplementation((event, handler) => {
    handlers[event] = handler
    return () => undefined
  })
  return handlers
}

vi.mock('@/services/socket', async () => (await import('./chatPanelModules.fixtures')).socketModule)

vi.mock('@/services/harness.api', async () => ({
  ...(await (await import('./chatPanelModules.fixtures')).harnessApiModule()),
  steerHarnessSession: vi.fn(),
}))

vi.mock('@/stores/skills', async () => (await import('./chatPanelModules.fixtures')).skillsModule)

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

    function makeSteer(id: string) {
      return {
        ...{ id, content: `Steer ${id}`, skill_ids: [], client_message_ids: [] },
        created_at: '2026-10-16T10:00:00Z',
      }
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
    })

    it('stops the open chat, also while a message is on its way', async () => {
      const { store, input } = await mountBusyRoot()
      vi.mocked(steerHarnessSession).mockReturnValueOnce(new Promise(() => undefined))
      const abort = vi.spyOn(store, 'abortSession').mockResolvedValue(undefined)

      input.vm.$emit('send', USE_PNPM)
      await flushPromises()
      expect(input.props('run')).toMatchObject({ sending: true, stoppable: true })
      input.vm.$emit('stop')
      await flushPromises()

      expect(abort).toHaveBeenCalledWith('session-root')
    })

    it('keeps other chats usable while one waits for its answer, and its row for the return', async () => {
      vi.useFakeTimers()
      try {
        const { wrapper, store, input } = await mountBusyRoot()
        vi.mocked(steerHarnessSession).mockReturnValueOnce(new Promise(() => undefined))
        const sendingRows = () =>
          wrapper
            .findComponent({ name: 'HarnessSheetStack' })
            .props('sheets')
            .flatMap((sheet: { sending?: { content: string }[] }) => sheet.sending ?? [])
            .map(({ content }: { content: string }) => content)
        store.sessions = [...store.sessions, makeSession({ id: 'other' })]
        input.vm.$emit('send', USE_PNPM)
        await vi.advanceTimersByTimeAsync(1000)
        expect(sendingRows()).toEqual(['Use pnpm'])

        store.setActiveSession('other')
        await flushPromises()
        expect(input.props('run')).toMatchObject({ sending: false })
        expect(sendingRows()).toEqual([])

        // Leaving the workspace forgets its chats, not what is on its way.
        store.reset()
        store.sessions = [makeSession({ status: 'busy' })]
        store.setActiveSession('session-root')
        await flushPromises()
        expect(input.props('run')).toMatchObject({ sending: true })
        expect(sendingRows()).toEqual(['Use pnpm'])
      } finally {
        vi.useRealTimers()
      }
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
        client_message_ids: [],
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
        client_message_id: expect.any(String) as string,
      })
      expect(success).toHaveBeenCalledWith('New chat scheduled', expect.stringContaining(', '))
      expect(createSession).not.toHaveBeenCalled()
    })

    it('sends now, reschedules and withdraws scheduled messages from the queue sheet', async () => {
      const { store, input, stack } = await mountPanel([makeSession()])
      const sendNow = vi.spyOn(store, 'sendScheduledMessageNow').mockResolvedValue(true)
      const reschedule = vi.spyOn(store, 'rescheduleMessage').mockResolvedValue(true)
      const withdraw = vi
        .spyOn(store, 'withdrawScheduledMessage')
        .mockResolvedValueOnce(true)
        .mockResolvedValueOnce(false)

      stack().vm.$emit('send-scheduled', 'a')
      stack().vm.$emit('reschedule-scheduled', 'b', at)
      stack().vm.$emit('withdraw-scheduled', 'c')
      await flushPromises()
      stack().vm.$emit('withdraw-scheduled', 'd')
      await flushPromises()

      expect(sendNow).toHaveBeenCalledWith('session-root', 'a')
      expect(reschedule).toHaveBeenCalledWith('session-root', 'b', at)
      expect(withdraw).toHaveBeenCalledWith('session-root', 'c')
      // The user goes on with the withdrawn text; a message sent meanwhile changes nothing.
      expect(input.emitted('focused')).toHaveLength(1)
    })

    it('applies scheduled-message snapshots from the workspace socket only', async () => {
      const handlers = socketHandlers()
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
