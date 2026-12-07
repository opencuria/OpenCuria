import { beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'

import { useHarnessEvents } from './useHarnessEvents'

const socket = vi.hoisted(() => ({
  handlers: new Map<string, (data: never) => void>(),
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
  onEvent: (event: string, handler: (data: never) => void) => {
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

/** Deliver a server event as the socket would. */
function emit(event: string, data: Record<string, unknown>): void {
  const handler = socket.handlers.get(event)
  if (!handler) throw new Error(`no listener for ${event}`)
  handler({ workspace_id: 'ws-1', session_id: 's1', ...data } as never)
}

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
    emit('harness.todo_updated', { todos: [] })
    emit('harness.todo_updated', { workspace_id: 'ws-2', todos: [] })
    emit('harness.steer_queue', { steers: [] })
    emit('harness.scheduled_messages', { messages: [] })
    emit('harness.session_summary', { summary: 'Done' })
    emit('harness.subtask_finished', {})
    expect(harness.handleTodoUpdated).toHaveBeenCalledTimes(1)
    expect(harness.handleSteerQueue).toHaveBeenCalledWith('s1', [])
    expect(harness.handleScheduledMessages).toHaveBeenCalledWith('s1', [])
    expect(harness.handleSessionSummary).toHaveBeenCalledWith('s1', 'Done')
    expect(harness.handleSubtaskFinished).toHaveBeenCalled()
  })

  it('applies part deltas and reloads parts after a compaction', () => {
    connect()
    emit('harness.part_updated', {
      delta: {},
      step: 2,
      part_id: 'p',
      part_position: 1,
      message_id: 'm',
    })
    expect(harness.handlePartUpdated).toHaveBeenCalledWith(
      's1',
      {},
      {
        step: 2,
        partId: 'p',
        partPosition: 1,
        messageId: 'm',
      },
    )
    expect(harness.fetchParts).not.toHaveBeenCalled()
    emit('harness.part_updated', { delta: { compaction: true } })
    expect(harness.fetchParts).toHaveBeenCalledWith('s1')
  })

  it('loads a server-opened turn and refreshes parts and todos when a run ends', () => {
    connect()
    emit('harness.session_status', { status: 'busy', user_message_id: 'u1', model: 'm' })
    expect(harness.ensureUserTurnLoaded).toHaveBeenCalledWith('s1', 'u1')
    emit('harness.session_status', { status: 'idle', user_message_id: 'u2' })
    expect(harness.ensureUserTurnLoaded).toHaveBeenCalledTimes(1)
    expect(harness.refreshPartsAfterIdle).toHaveBeenCalledWith('s1')
    expect(harness.fetchTodos).toHaveBeenCalledWith('s1')
    expect(harness.handleSessionStatus).toHaveBeenCalledTimes(2)
  })

  it('opens and resolves permission and question gates', () => {
    connect()
    emit('harness.permission_required', { request_id: 'r1', tool: 'bash', pattern: 'ls' })
    emit('harness.permission_required', { request_id: 'r1', decision: 'allow' })
    emit('harness.permission_required', { request_id: '' })
    expect(harness.handlePermissionRequired).toHaveBeenCalledTimes(1)
    expect(harness.handlePermissionResolved).toHaveBeenCalledWith('r1', 'allow')
    emit('harness.question_required', { request_id: 'q1', status: 'pending', questions: [] })
    emit('harness.question_required', { request_id: 'q1', status: 'answered' })
    expect(harness.handleQuestionRequired).toHaveBeenCalledWith(
      expect.objectContaining({ request_id: 'q1', status: 'pending' }),
    )
    expect(harness.handleQuestionResolved).toHaveBeenCalledWith('q1', 'answered')
  })

  it('loads a started subtask chat', () => {
    connect()
    emit('harness.subtask_started', { child_session_id: null })
    expect(harness.fetchSessions).not.toHaveBeenCalled()
    emit('harness.subtask_started', { child_session_id: 'child' })
    expect(harness.handleSubtaskStarted).toHaveBeenCalledTimes(2)
    expect(harness.fetchSessions).toHaveBeenCalledWith('ws-1')
    expect(harness.fetchParts).toHaveBeenCalledWith('child')
  })

  it('reconciles the open chat after a reconnect and cleans up on disconnect', async () => {
    const events = connect()
    harness.activeSessionId = 's1'
    socket.reconnect[0]?.()
    await Promise.resolve()
    await Promise.resolve()
    expect(harness.handleSessionStatus).toHaveBeenCalledWith('s1', 'busy')
    expect(harness.fetchParts).toHaveBeenCalledWith('s1')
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
