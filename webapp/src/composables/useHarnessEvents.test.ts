import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import type { ServerEvents } from '@opencuria/chat-core/generated/realtimeFrontend'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { useHarnessEvents } from './useHarnessEvents'

/** What the double keeps of a listener: it delivers the payloads `emit` types per event. */
type Listener = (data: ServerEvents[keyof ServerEvents]) => void

const socket = vi.hoisted(() => ({
  handlers: new Map<string, Listener>(),
  reconnect: [] as (() => void)[],
  unsubscribed: 0,
}))

vi.mock('@/services/socket', () => ({
  subscribeToWorkspace: () => () => {
    socket.unsubscribed += 1
  },
  onReconnect: (handler: () => void) => {
    socket.reconnect.push(handler)
    return () => socket.reconnect.splice(socket.reconnect.indexOf(handler), 1)
  },
  onEvent: (event: string, handler: Listener) => {
    socket.handlers.set(event, handler)
    return () => socket.handlers.delete(event)
  },
}))

const harness = reactive({
  activeSessionId: null as string | null,
  sessions: [buildHarnessSession({ id: 's1', status: 'busy' })],
  fetchSessions: vi.fn(() => Promise.resolve()),
  fetchParts: vi.fn(() => Promise.resolve()),
  fetchTodos: vi.fn(() => Promise.resolve()),
  refreshPartsAfterIdle: vi.fn(() => Promise.resolve()),
  ensureUserTurnLoaded: vi.fn(() => Promise.resolve()),
  handlePartUpdated: vi.fn(),
  handleTodoUpdated: vi.fn(),
  handleSteerQueue: vi.fn(),
  handleScheduledMessages: vi.fn(),
  handleSubtaskStarted: vi.fn(),
  handleSubtaskFinished: vi.fn(),
  handleSessionStatus: vi.fn(),
  handleSessionSummary: vi.fn(),
  handlePermissionRequired: vi.fn(),
  handlePermissionResolved: vi.fn(),
  handleQuestionRequired: vi.fn(),
  handleQuestionResolved: vi.fn(),
})
vi.mock('@/stores/harness', () => ({ useHarnessStore: () => harness }))

const previews = vi.hoisted(() => ({ show: vi.fn() }))
vi.mock('@/stores/previews', () => ({ usePreviewsStore: () => previews }))
const sidePanel = vi.hoisted(() => ({ open: vi.fn() }))
vi.mock('@/stores/sidePanel', () => ({ useSidePanelStore: () => sidePanel }))

/** Deliver a server event as the socket would. */
function emit<E extends keyof ServerEvents>(event: E, data: ServerEvents[E]): void {
  const handler = socket.handlers.get(event)
  if (!handler) throw new Error(`no listener for ${event}`)
  handler(data)
}

/** Routing keys of session s1 in workspace ws-1. */
const S1 = { workspace_id: 'ws-1', session_id: 's1' }
const TURN = { ...S1, message_id: 'm' }
const GATE = { ...S1, root_session_id: 's1' }
const SUBTASK = { ...TURN, subtask_id: 't', agent: 'explore', description: 'Look', part_id: 'p' }
const STATUS = { ...S1, model: 'm', reasoning_effort: '' }

function connect() {
  const events = useHarnessEvents(() => 'ws-1')
  events.connect()
  return events
}

beforeEach(() => {
  vi.clearAllMocks()
  socket.handlers.clear()
  socket.reconnect.length = 0
  socket.unsubscribed = 0
  harness.activeSessionId = null
})

describe('useHarnessEvents', () => {
  it('forwards this workspace events only', () => {
    connect()
    emit('harness.todo_updated', { ...TURN, todos: [] })
    emit('harness.todo_updated', { ...TURN, workspace_id: 'ws-2', todos: [] })
    emit('harness.steer_queue', { ...S1, steers: [] })
    emit('harness.scheduled_messages', { ...S1, messages: [] })
    emit('harness.session_summary', { ...S1, summary: 'Done' })
    emit('harness.subtask_finished', { ...TURN, subtask_id: 't', status: 'completed', summary: '' })
    expect(harness.handleTodoUpdated).toHaveBeenCalledTimes(1)
    expect(harness.handleSteerQueue).toHaveBeenCalledWith('s1', [])
    expect(harness.handleScheduledMessages).toHaveBeenCalledWith('s1', [])
    expect(harness.handleSessionSummary).toHaveBeenCalledWith('s1', 'Done')
    expect(harness.handleSubtaskFinished).toHaveBeenCalled()
  })

  it('applies part deltas and reloads parts after a compaction', () => {
    connect()
    emit('harness.part_updated', {
      ...TURN,
      delta: {},
      step: 2,
      part_id: 'p',
      part_position: 1,
      text_offset: 7,
    })
    expect(harness.handlePartUpdated).toHaveBeenCalledWith(
      's1',
      {},
      {
        step: 2,
        partId: 'p',
        partPosition: 1,
        textOffset: 7,
        messageId: 'm',
      },
    )
    expect(harness.fetchParts).not.toHaveBeenCalled()
    emit('harness.part_updated', { ...TURN, delta: { compaction: true } })
    expect(harness.fetchParts).toHaveBeenCalledWith('s1')
  })

  it('opens the preview at the element a finished preview_show call names', () => {
    connect()
    const shown = { process: 'web', selector: '#save', text: '', note: 'Here', path: '/a' }
    emit('harness.part_updated', {
      ...TURN,
      delta: { state: 'running', display: { preview_show: shown } },
    })
    expect(previews.show).not.toHaveBeenCalled()
    emit('harness.part_updated', {
      ...TURN,
      delta: { state: 'completed', display: { preview_show: shown } },
    })
    expect(previews.show).toHaveBeenCalledWith('ws-1', shown)
    expect(sidePanel.open).toHaveBeenCalledWith('preview')
  })

  it('loads a server-opened turn and refreshes parts and todos when a run ends', () => {
    connect()
    emit('harness.session_status', { ...STATUS, status: 'busy', user_message_id: 'u1' })
    expect(harness.ensureUserTurnLoaded).toHaveBeenCalledWith('s1', 'u1')
    emit('harness.session_status', { ...STATUS, status: 'idle', user_message_id: 'u2' })
    expect(harness.ensureUserTurnLoaded).toHaveBeenCalledTimes(1)
    expect(harness.refreshPartsAfterIdle).toHaveBeenCalledWith('s1')
    expect(harness.fetchTodos).toHaveBeenCalledWith('s1')
    expect(harness.handleSessionStatus).toHaveBeenCalledTimes(2)
  })

  it('opens and resolves permission and question gates', () => {
    connect()
    const asked = { ...GATE, tool: 'bash', pattern: 'ls', title: '', call_id: '', agent_name: '' }
    emit('harness.permission_required', { ...asked, request_id: 'r1' })
    emit('harness.permission_required', {
      ...GATE,
      request_id: 'r1',
      decision: 'allow',
      remember: '',
    })
    emit('harness.permission_required', { ...asked, request_id: '' })
    expect(harness.handlePermissionRequired).toHaveBeenCalledTimes(1)
    expect(harness.handlePermissionResolved).toHaveBeenCalledWith('r1', 'allow')
    emit('harness.question_required', {
      ...GATE,
      request_id: 'q1',
      status: 'pending',
      questions: [],
      call_id: '',
      agent_name: '',
    })
    emit('harness.question_required', { ...GATE, request_id: 'q1', status: 'answered' })
    expect(harness.handleQuestionRequired).toHaveBeenCalledWith(
      expect.objectContaining({ request_id: 'q1', status: 'pending' }),
    )
    expect(harness.handleQuestionResolved).toHaveBeenCalledWith('q1', 'answered')
  })

  it('loads a started subtask chat', () => {
    connect()
    emit('harness.subtask_started', SUBTASK)
    expect(harness.fetchSessions).not.toHaveBeenCalled()
    emit('harness.subtask_started', { ...SUBTASK, child_session_id: 'child' })
    expect(harness.handleSubtaskStarted).toHaveBeenCalledTimes(2)
    expect(harness.fetchSessions).toHaveBeenCalledWith('ws-1', true)
    expect(harness.fetchParts).toHaveBeenCalledWith('child')
  })

  it('loads the list once after a reconnect without an open chat', async () => {
    connect()
    // The user opens a chat, which loads itself, while the list is on its way.
    harness.fetchSessions.mockImplementationOnce(() => {
      harness.activeSessionId = 's1'
      return Promise.resolve()
    })
    socket.reconnect[0]?.()
    await Promise.resolve()
    await Promise.resolve()
    expect(harness.fetchSessions.mock.calls).toEqual([['ws-1', true]])
    expect(harness.handleSessionStatus).not.toHaveBeenCalled()
    expect(harness.fetchParts).not.toHaveBeenCalled()
  })

  it('reconciles the open chat after a reconnect and cleans up on disconnect', async () => {
    const events = connect()
    harness.activeSessionId = 's1'
    socket.reconnect[0]?.()
    await Promise.resolve()
    await Promise.resolve()
    expect(harness.handleSessionStatus).toHaveBeenCalledWith('s1', 'busy')
    // Afresh: a load from before the interruption is not enough.
    expect(harness.fetchSessions).toHaveBeenCalledWith('ws-1', true)
    expect(harness.fetchParts).toHaveBeenCalledWith('s1', true, true)
    harness.handleSessionStatus.mockClear()
    harness.fetchSessions.mockImplementationOnce(() => {
      harness.activeSessionId = 's2'
      return Promise.resolve()
    })
    harness.activeSessionId = 's1'
    socket.reconnect[0]?.()
    await Promise.resolve()
    await Promise.resolve()
    expect(harness.handleSessionStatus).not.toHaveBeenCalled()
    events.disconnect()
    expect(socket.handlers.size).toBe(0)
    expect(socket.reconnect).toEqual([])
    expect(socket.unsubscribed).toBe(1)
  })
})
