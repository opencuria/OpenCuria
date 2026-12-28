/** Real-time reducers of the harness store, called from socket handlers. */

import type {
  HarnessMessage,
  HarnessPartDelta,
  HarnessPermissionRequest,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSession,
  HarnessSteer,
  HarnessSubtaskFinishedEvent,
  HarnessSubtaskStartedEvent,
  HarnessTodo,
} from '@opencuria/chat-core/harness'
import {
  type HarnessPartDeltaOptions,
  applyPartDelta,
  applySubtaskFinished,
  applySubtaskStarted,
  applyTodoUpdate,
  ensureBusyAssistant,
  findHarnessMessage,
  routeAssistantMessage,
} from '@opencuria/chat-core/harnessReducer'
import { sortHarnessParts } from '@opencuria/chat-core/harnessSnapshots'
import { missedLength } from '@opencuria/chat-core/streamedOutput'
import { nonEmpty } from '@opencuria/chat-core/text'
import { clearQuestionInputCache } from '@/lib/questionInputCache'
import { omitKeys } from '@/lib/records'
import { definedProps } from '@/lib/utils'
import { useAuthStore } from '../auth'
import type { HarnessActions, HarnessState } from './state'

/** Run settings a status event may carry for the session and its running turn. */
interface RunExtras {
  model?: string | undefined
  reasoning_effort?: string | undefined
}

interface StatusExtras extends RunExtras {
  message_id?: string | undefined
  user_message_id?: string | undefined
}

/** The assistant message a status event names (else the last message), while it runs. */
function runningAssistant(
  state: HarnessState,
  sessionId: string,
  messageId?: string,
): HarnessMessage | undefined {
  const messages = state.messagesBySession.value[sessionId] ?? []
  const target = messageId ? findHarnessMessage(messages, messageId) : messages[messages.length - 1]
  return target?.role === 'assistant' && target.completed_at == null ? target : undefined
}

/** The run's model and effort: the event's, else the session's. */
function runSettings(
  state: HarnessState,
  sessionId: string,
  extras?: RunExtras,
): { model: string; effort: string } {
  const session = state.sessions.value.find((s) => s.id === sessionId)
  return {
    model: nonEmpty(extras?.model) ?? nonEmpty(session?.model) ?? '',
    effort: extras?.reasoning_effort ?? session?.reasoning_effort ?? '',
  }
}

/** Streamed turns: routing deltas and subtasks to the live assistant message. */
function createLiveTurns(state: HarnessState, harness: HarnessActions) {
  /** Route by persisted message ID, ignoring discarded or completed turns. */
  function resolveLiveMessage(
    sessionId: string,
    messageId: string,
  ): { messages: HarnessMessage[]; message: HarnessMessage } | null {
    if (harness.isDiscardedMessage(sessionId, messageId)) return null
    const messages = harness.messagesFor(sessionId)
    const existing = findHarnessMessage(messages, messageId)
    if (existing) {
      if (existing.role !== 'assistant') return null
      if (existing.completed_at != null) return null
      return { messages, message: existing }
    }
    // An unknown server id is a fresh turn (e.g. busy arrived late after a
    // missed idle event). Only a known completed id is provably stale.
    return { messages, message: routeAssistantMessage(messages, sessionId, messageId) }
  }

  function stampRunModel(sessionId: string, messageId?: string, extras?: RunExtras): void {
    const last = runningAssistant(state, sessionId, messageId)
    if (!last) return
    const { model, effort } = runSettings(state, sessionId, extras)
    if (!last.model && model) last.model = model
    if (!last.reasoning_effort && effort) last.reasoning_effort = effort
  }

  function stampAssistantCompleted(sessionId: string, messageId?: string): void {
    const last = runningAssistant(state, sessionId, messageId)
    if (last) last.completed_at = new Date().toISOString()
  }

  function handlePartUpdated(
    sessionId: string,
    delta: HarnessPartDelta,
    opts: HarnessPartDeltaOptions,
  ): void {
    const routed = resolveLiveMessage(sessionId, opts.messageId)
    if (!routed) return
    const missed = () => missedLength(routed.message.parts.find((part) => part.id === opts.partId))
    const before = missed()
    applyPartDelta(routed.messages, sessionId, delta, opts)
    stampRunModel(sessionId, opts.messageId)
    // Text got lost on the way; a snapshot has it (that of reasoning it leaves out).
    if (delta.text && missed() > before) void harness.fetchParts(sessionId, true, true)
  }

  function handleSubtaskStarted(
    sessionId: string,
    event: Omit<HarnessSubtaskStartedEvent, 'workspace_id' | 'session_id'>,
  ): void {
    const routed = resolveLiveMessage(sessionId, event.message_id)
    if (!routed) return
    applySubtaskStarted(routed.message, sessionId, {
      ...event,
      workspace_id: '',
      session_id: sessionId,
    })
    routed.message.parts = sortHarnessParts(routed.message.parts)
    stampRunModel(sessionId, event.message_id)
  }

  function handleSubtaskFinished(
    sessionId: string,
    event: Omit<HarnessSubtaskFinishedEvent, 'workspace_id' | 'session_id'>,
  ): void {
    const routed = resolveLiveMessage(sessionId, event.message_id)
    if (!routed) return
    applySubtaskFinished(routed.message, {
      ...event,
      workspace_id: '',
      session_id: sessionId,
    })
  }

  return {
    stampRunModel,
    stampAssistantCompleted,
    handlePartUpdated,
    handleSubtaskStarted,
    handleSubtaskFinished,
  }
}

type LiveTurns = ReturnType<typeof createLiveTurns>

/** Session status events: the session row, the running turn and its read state. */
function createSessionStatus(state: HarnessState, harness: HarnessActions, turns: LiveTurns) {
  const { sessions, viewingSessionId } = state

  function applyToSession(
    session: HarnessSession,
    status: HarnessSession['status'],
    extras?: StatusExtras,
  ): void {
    // Busy sessions remain protected; account for streamed growth once the
    // run settles instead of recalculating its size on every delta.
    const change = definedProps({
      status,
      // The summary describes the finished run; the backend clears it too.
      summary: status === 'busy' ? '' : undefined,
      // The event names the run's model: a chat stored without a model ran on
      // its agent's default and keeps following it.
      model: session.model ? nonEmpty(extras?.model) : undefined,
      reasoning_effort: extras?.reasoning_effort,
    })
    harness.changeSession(session, change)
  }

  /** The list that brings the chat may be on its way with the status from before. */
  function noteUnlisted(sessionId: string, status: HarnessSession['status']): void {
    harness.noteChange(
      sessionId,
      status === 'busy'
        ? { status, summary: '' }
        : { status, unread: viewingSessionId.value !== sessionId },
    )
  }

  function startTurn(sessionId: string, session?: HarnessSession, extras?: StatusExtras): void {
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
    turns.stampRunModel(sessionId, extras?.message_id, extras)
    if (session && !session.manual_unread) harness.changeSession(session, { unread: false })
  }

  function settleTurn(sessionId: string, session?: HarnessSession, extras?: StatusExtras): void {
    turns.stampRunModel(sessionId, extras?.message_id, extras)
    turns.stampAssistantCompleted(sessionId, extras?.message_id)
    // Include sessions first populated only by streamed deltas in the LRU.
    harness.touchTranscript(sessionId, true)
    harness.trimInactiveTranscripts()
    if (session) harness.changeSession(session, { unread: true })
    if (viewingSessionId.value === sessionId) harness.markViewedSessionRead()
  }

  function handleSessionStatus(
    sessionId: string,
    status: HarnessSession['status'],
    extras?: StatusExtras,
  ): void {
    if (harness.isDiscardedMessage(sessionId, extras?.message_id)) return
    const session = sessions.value.find((s) => s.id === sessionId)
    if (session) applyToSession(session, status, extras)
    else noteUnlisted(sessionId, status)
    if (status === 'busy') startTurn(sessionId, session, extras)
    else settleTurn(sessionId, session, extras)
  }

  return { handleSessionStatus }
}

/** Permission and question gates opened and settled by the server. */
function createGateEvents(state: HarnessState) {
  const { pendingPermissions, pendingQuestions, settledGates } = state

  function handlePermissionRequired(request: HarnessPermissionRequest): void {
    pendingPermissions.value[request.request_id] = { ...request, status: 'pending' }
  }

  function handlePermissionResolved(requestId: string, decision: string): void {
    settledGates.add(requestId)
    const pending = pendingPermissions.value[requestId]
    if (!pending) return
    pending.status = decision === 'reject' ? 'rejected' : 'approved'
    pendingPermissions.value = omitKeys(pendingPermissions.value, requestId)
  }

  function handleQuestionRequired(request: HarnessQuestionRequest): void {
    pendingQuestions.value[request.request_id] = { ...request, status: 'pending' }
  }

  function handleQuestionResolved(requestId: string, status: string): void {
    settledGates.add(requestId)
    const request = pendingQuestions.value[requestId]
    if (request) {
      const auth = useAuthStore()
      clearQuestionInputCache(
        { userId: auth.user?.id, organizationId: auth.activeOrganizationId },
        request,
      )
    }
    pendingQuestions.value = omitKeys(pendingQuestions.value, requestId)
    if (status === 'answered') return
  }

  return {
    handlePermissionRequired,
    handlePermissionResolved,
    handleQuestionRequired,
    handleQuestionResolved,
  }
}

export function createRealtime(state: HarnessState, harness: HarnessActions) {
  const { sessions, todosBySession } = state
  const turns = createLiveTurns(state, harness)

  function handleTodoUpdated(sessionId: string, todos: HarnessTodo[]): void {
    todosBySession.value[sessionId] = applyTodoUpdate({ todos })
    harness.trimInactiveTranscripts()
  }

  function handleSessionSummary(sessionId: string, summary: string): void {
    const session = sessions.value.find((s) => s.id === sessionId)
    // A newer run already started: its own summary will follow when it settles.
    if (session?.status === 'idle') harness.changeSession(session, { summary })
  }

  /** `harness.steer_queue`: full snapshot of the queued steers. */
  function handleSteerQueue(sessionId: string, steers: HarnessSteer[] | undefined): void {
    harness.setQueuedSteers(sessionId, steers ?? [])
    harness.settleQueues(sessionId)
  }

  /** `harness.scheduled_messages`: full snapshot of the scheduled messages. */
  function handleScheduledMessages(
    sessionId: string,
    messages: HarnessScheduledMessage[] | undefined,
  ): void {
    harness.setScheduledMessages(sessionId, messages ?? [])
    harness.settleQueues(sessionId)
  }

  return {
    handlePartUpdated: turns.handlePartUpdated,
    handleTodoUpdated,
    handleSessionSummary,
    handleSteerQueue,
    handleScheduledMessages,
    handleSubtaskStarted: turns.handleSubtaskStarted,
    handleSubtaskFinished: turns.handleSubtaskFinished,
    ...createSessionStatus(state, harness, turns),
    ...createGateEvents(state),
  }
}
