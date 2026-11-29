/** Real-time reducers of the harness store, called from socket handlers. */

import type {
  HarnessMessage,
  HarnessPartDelta,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSteer,
  HarnessTodo,
} from '@opencuria/chat-core/harness'
import {
  applyPartDelta,
  applySubtaskFinished,
  applySubtaskStarted,
  applyTodoUpdate,
  ensureBusyAssistant,
  routeAssistantMessage,
} from '@opencuria/chat-core/harnessReducer'
import { sortHarnessParts } from '@opencuria/chat-core/harnessSnapshots'
import { clearQuestionInputCache } from '@/lib/questionInputCache'
import { useAuthStore } from '../auth'
import type { HarnessActions, HarnessState } from './state'

export function createRealtime(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    messagesBySession,
    todosBySession,
    pendingPermissions,
    pendingQuestions,
    viewingSessionId,
  } = state

  /** Route by persisted message ID, ignoring discarded or completed turns. */
  function resolveLiveMessage(
    sessionId: string,
    messageId: string,
  ): { messages: HarnessMessage[]; message: HarnessMessage } | null {
    if (harness.isDiscardedMessage(sessionId, messageId)) return null
    const messages = harness.messagesFor(sessionId)
    const existing = messages.find((m) => m.id === messageId)
    if (existing) {
      if (existing.role !== 'assistant') return null
      if (existing.completed_at != null) return null
      return { messages, message: existing }
    }
    // An unknown server id is a fresh turn (e.g. busy arrived late after a
    // missed idle event). Only a known completed id is provably stale.
    return { messages, message: routeAssistantMessage(messages, sessionId, messageId) }
  }

  function handlePartUpdated(
    sessionId: string,
    delta: HarnessPartDelta,
    opts: { step?: number; partId?: string | null; partPosition?: number; messageId: string },
  ): void {
    const routed = resolveLiveMessage(sessionId, opts.messageId)
    if (!routed) return
    applyPartDelta(routed.messages, sessionId, delta, {
      step: opts.step,
      partId: opts.partId,
      partPosition: opts.partPosition,
      messageId: opts.messageId,
    })
    stampRunModel(sessionId, opts.messageId)
  }

  function handleTodoUpdated(sessionId: string, todos: HarnessTodo[]): void {
    todosBySession.value[sessionId] = applyTodoUpdate(todosBySession.value[sessionId] ?? [], {
      todos,
    })
    harness.trimInactiveTranscripts()
  }

  function handleSessionSummary(sessionId: string, summary: string): void {
    const session = sessions.value.find((s) => s.id === sessionId)
    // A newer run already started: its own summary will follow when it settles.
    if (session && session.status === 'idle') session.summary = summary
  }

  /** `harness.steer_queue`: full snapshot of the queued steers. */
  function handleSteerQueue(sessionId: string, steers: HarnessSteer[] | undefined): void {
    harness.setQueuedSteers(sessionId, steers ?? [])
  }

  /** `harness.scheduled_messages`: full snapshot of the scheduled messages. */
  function handleScheduledMessages(
    sessionId: string,
    messages: HarnessScheduledMessage[] | undefined,
  ): void {
    harness.setScheduledMessages(sessionId, messages ?? [])
  }

  function handleSubtaskStarted(
    sessionId: string,
    event: {
      subtask_id: string
      agent: string
      description: string
      part_id: string
      part_position?: number
      child_session_id?: string
      model?: string
      reasoning_effort?: string
      message_id: string
    },
  ): void {
    const routed = resolveLiveMessage(sessionId, event.message_id)
    if (!routed) return
    applySubtaskStarted(routed.message, sessionId, {
      workspace_id: '',
      session_id: sessionId,
      message_id: event.message_id,
      subtask_id: event.subtask_id,
      agent: event.agent,
      description: event.description,
      part_id: event.part_id,
      part_position: event.part_position,
      child_session_id: event.child_session_id,
      model: event.model,
      reasoning_effort: event.reasoning_effort,
    })
    routed.message.parts = sortHarnessParts(routed.message.parts)
    stampRunModel(sessionId, event.message_id)
  }

  function handleSubtaskFinished(
    sessionId: string,
    event: {
      subtask_id: string
      agent?: string
      status: string
      summary: string
      child_session_id?: string
      message_id: string
    },
  ): void {
    const routed = resolveLiveMessage(sessionId, event.message_id)
    if (!routed) return
    applySubtaskFinished(routed.message, {
      workspace_id: '',
      session_id: sessionId,
      message_id: event.message_id,
      subtask_id: event.subtask_id,
      agent: event.agent,
      status: event.status,
      summary: event.summary,
      child_session_id: event.child_session_id,
    })
  }

  function stampRunModel(
    sessionId: string,
    messageId?: string,
    extras?: { model?: string; reasoning_effort?: string },
  ): void {
    const session = sessions.value.find((s) => s.id === sessionId)
    const messages = messagesBySession.value[sessionId]
    const target = messageId
      ? messages?.find((m) => m.id === messageId && m.role === 'assistant')
      : messages?.[messages.length - 1]
    const last = target?.role === 'assistant' ? target : undefined
    if (!last || last.completed_at != null) return
    const model = extras?.model || session?.model || ''
    const effort =
      extras?.reasoning_effort !== undefined
        ? extras.reasoning_effort
        : (session?.reasoning_effort ?? '')
    if (!last.model && model) last.model = model
    if (!last.reasoning_effort && effort) last.reasoning_effort = effort
  }

  function stampAssistantCompleted(sessionId: string, messageId?: string): void {
    const messages = messagesBySession.value[sessionId]
    const target = messageId
      ? messages?.find((m) => m.id === messageId && m.role === 'assistant')
      : messages?.[messages.length - 1]
    const last = target?.role === 'assistant' ? target : undefined
    if (!last || last.completed_at != null) return
    last.completed_at = new Date().toISOString()
  }

  function handleSessionStatus(
    sessionId: string,
    status: HarnessSession['status'],
    extras?: {
      model?: string
      reasoning_effort?: string
      message_id?: string
      user_message_id?: string
    },
  ): void {
    if (harness.isDiscardedMessage(sessionId, extras?.message_id)) return
    const session = sessions.value.find((s) => s.id === sessionId)
    if (session) {
      session.status = status
      // The summary describes the finished run; the backend clears it too.
      if (status === 'busy') session.summary = ''
      // Busy sessions remain protected; account for streamed growth once the
      // run settles instead of recalculating its size on every delta.
      if (extras?.model) session.model = extras.model
      if (extras?.reasoning_effort !== undefined) {
        session.reasoning_effort = extras.reasoning_effort
      }
    }
    if (status === 'busy') {
      // Already-completed parts are immutable history and remain detail-loadable
      // while the new turn runs; never invalidate their in-flight hydration.
      // Anchor the fresh turn before the first delta arrives: create the
      // server-id assistant shell after the (possibly optimistic)
      // follow-up user so deltas route to the new turn — never to the
      // previous answer — and Thinking shows on the fresh empty turn.
      if (extras?.message_id) {
        ensureBusyAssistant(
          harness.messagesFor(sessionId),
          sessionId,
          extras.message_id,
          extras.user_message_id,
        )
      }
      stampRunModel(sessionId, extras?.message_id, extras)
      if (session && !session.manual_unread) session.unread = false
      return
    }
    stampRunModel(sessionId, extras?.message_id, extras)
    if (status === 'idle') {
      stampAssistantCompleted(sessionId, extras?.message_id)
      // Include sessions first populated only by streamed deltas in the LRU.
      harness.touchTranscript(sessionId, true)
      harness.trimInactiveTranscripts()
      if (viewingSessionId.value === sessionId && !session?.manual_unread) {
        if (session) session.unread = true
        void harness.markSessionRead(sessionId)
        return
      }
      if (session) session.unread = true
      return
    }
    if (session && !session.manual_unread) session.unread = false
  }

  function handlePermissionRequired(request: HarnessPermissionRequest): void {
    pendingPermissions.value[request.request_id] = { ...request, status: 'pending' }
  }

  function handlePermissionResolved(requestId: string, decision: string): void {
    const pending = pendingPermissions.value[requestId]
    if (!pending) return
    pending.status = decision === 'reject' ? 'rejected' : 'approved'
    delete pendingPermissions.value[requestId]
  }

  function handleQuestionRequired(request: HarnessQuestionRequest): void {
    pendingQuestions.value[request.request_id] = { ...request, status: 'pending' }
  }

  function handleQuestionResolved(requestId: string, status: string): void {
    const request = pendingQuestions.value[requestId]
    if (request) {
      const auth = useAuthStore()
      clearQuestionInputCache(
        { userId: auth.user?.id, organizationId: auth.activeOrganizationId },
        request,
      )
    }
    delete pendingQuestions.value[requestId]
    if (status === 'answered') return
  }

  return {
    handlePartUpdated,
    handleTodoUpdated,
    handleSessionSummary,
    handleSteerQueue,
    handleScheduledMessages,
    handleSubtaskStarted,
    handleSubtaskFinished,
    handleSessionStatus,
    handlePermissionRequired,
    handlePermissionResolved,
    handleQuestionRequired,
    handleQuestionResolved,
  }
}
