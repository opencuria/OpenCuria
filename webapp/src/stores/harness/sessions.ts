/** User actions on harness sessions: selection, turns, edits and gate answers. */

import type {
  HarnessPermissionResponse,
  HarnessQuestionRequest,
  HarnessSession,
  HarnessSessionMode,
} from '@opencuria/chat-core/harness'
import { hasDeliveredSteer } from '@opencuria/chat-core/harnessReducer'
import { shouldMarkViewedSessionRead } from '@opencuria/chat-core/harnessReadState'
import {
  createOptimisticPrompt,
  withoutOptimisticPrompt,
} from '@opencuria/chat-core/optimisticPrompts'
import { ApiRequestError } from '@opencuria/client/api'
import {
  abortHarnessSession,
  createHarnessSession,
  deleteHarnessSession,
  dismissHarnessNotice,
  editHarnessMessage,
  forkHarnessSession,
  listHarnessSessions,
  patchHarnessSession,
  resolveHarnessPermission,
  resolveHarnessQuestion,
  sendHarnessMessage,
  setSessionMode,
} from '@/services/harness.api'
import { clearQuestionInputCache } from '@/lib/questionInputCache'
import { omitKeys } from '@/lib/records'
import { definedProps, errorMessage } from '@/lib/utils'
import { recordRecentModelUsage } from '@/services/recentModels'
import { sessionRecentModel } from '@opencuria/chat-core/recentModels'
import { useAuthStore } from '../auth'
import { useHarnessConversationStore } from '../harnessConversations'
import { useNotificationStore } from '../notifications'
import { useWorkspaceStore } from '../workspaces'
import type { NewChatDraft } from '../scheduledChat'
import type { HarnessActions, HarnessState, SendOptions } from './state'
import { harnessMessageIn } from '@opencuria/chat-core/harness'

/** External defaults are resolved server-side; remember the admitted selection. */
function recordComposerModelUsage(session: HarnessSession, model: string): void {
  const used = sessionRecentModel(session, model)
  if (used) recordRecentModelUsage(used)
}

/** Unread flags of a session row or its conversation entry. */
interface ReadMarks {
  unread?: boolean | undefined
  manual_unread?: boolean | undefined
}

function hasUnreadMarks(...rows: (ReadMarks | undefined)[]): boolean {
  return rows.some((row) => Boolean(row?.unread) || Boolean(row?.manual_unread))
}

/** No transcript is loaded for the selected session (or for any, without a selection). */
function messagesForAnySessionEmpty(state: HarnessState): boolean {
  const { activeSessionId, messagesBySession } = state
  if (activeSessionId.value) {
    return (messagesBySession.value[activeSessionId.value] ?? []).length === 0
  }
  return Object.keys(messagesBySession.value).length === 0
}

/** Single session rows: replacing one and checking its workspace. */
function createSessionRows(state: HarnessState) {
  const { sessions } = state

  function upsertSession(session: HarnessSession): void {
    const idx = sessions.value.findIndex((s) => s.id === session.id)
    if (idx === -1) sessions.value.unshift(session)
    else sessions.value[idx] = session
  }

  function sessionTransitioning(sessionId: string): boolean {
    const session = sessions.value.find((item) => item.id === sessionId)
    return Boolean(session && useWorkspaceStore().isWorkspaceTransitioning(session.workspace_id))
  }

  return { upsertSession, sessionTransitioning }
}

/** The workspace's session list: one request per workspace, newer generations win. */
function createSessionList(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    activeSessionId,
    viewingSessionId,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    sessionFetches,
    counters,
  } = state

  /** Another workspace: forget the previous one's list, selection and transcripts. */
  function followWorkspace(workspaceId: string): void {
    if (counters.sessionsWorkspace === workspaceId) return
    const isWorkspaceSwitch = counters.sessionsWorkspace !== null
    counters.sessionsWorkspace = workspaceId
    counters.sessions += 1
    sessionFetches.clear()
    if (!isWorkspaceSwitch) return
    harness.clearTranscriptCaches()
    sessions.value = []
    harness.setActiveSession(null)
    viewingSessionId.value = null
    // A new workspace needs its own initial load; the chat must not
    // flash the previous workspace's skeleton state.
    sessionsLoaded.value = false
    sessionsLoadedWorkspace.value = null
  }

  /** Take over a listed result; forget sessions that left and a selection that went with them. */
  function applySessionList(result: HarnessSession[]): void {
    const previous = sessions.value
    sessions.value = result
    const sessionIds = new Set(result.map((session) => session.id))
    for (const session of previous) {
      if (!sessionIds.has(session.id)) harness.forgetTranscript(session.id)
    }
    const active = activeSessionId.value
    if (active && !sessionIds.has(active) && previous.some((session) => session.id === active)) {
      harness.setActiveSession(null)
    }
  }

  function listFlight(workspaceId: string): Promise<void> {
    const existing = sessionFetches.get(workspaceId)
    if (existing) return existing
    const generation = ++counters.sessions
    const flight = listHarnessSessions(workspaceId)
      .then((result) => {
        if (generation === counters.sessions) applySessionList(result)
      })
      .catch((e: unknown) => {
        if (generation === counters.sessions) {
          error.value = errorMessage(e, 'Failed to load harness sessions')
        }
      })
      .finally(() => {
        if (sessionFetches.get(workspaceId) === flight) sessionFetches.delete(workspaceId)
      })
    sessionFetches.set(workspaceId, flight)
    return flight
  }

  async function fetchSessions(workspaceId: string): Promise<void> {
    followWorkspace(workspaceId)
    const flight = listFlight(workspaceId)
    const generation = counters.sessions
    // `loading` gates the chat skeleton: only the very first workspace
    // load may show it. Same-workspace refreshes (e.g. subagent start
    // calling fetchSessions) must never hide rendered chat behind
    // skeletons.
    if (sessionsLoadedWorkspace.value !== workspaceId && messagesForAnySessionEmpty(state)) {
      loading.value = true
    }
    error.value = null
    await flight
    if (generation !== counters.sessions) return
    if (counters.sessionsWorkspace === workspaceId) {
      sessionsLoaded.value = true
      sessionsLoadedWorkspace.value = workspaceId
    }
    loading.value = false
  }

  return { fetchSessions }
}

/** The selected and the shown session, and their read marks. */
function createSelection(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession, activeSessionId, viewingSessionId, readFlights, counters } =
    state

  function setActiveSession(sessionId: string | null): void {
    if (activeSessionId.value !== sessionId) {
      const previous = activeSessionId.value
      if (previous) harness.touchTranscript(previous)
      counters.activeSelection += 1
    }
    activeSessionId.value = sessionId
    if (sessionId && messagesBySession.value[sessionId]) harness.touchTranscript(sessionId)
    harness.trimInactiveTranscripts()
  }

  function setViewingSession(sessionId: string | null): void {
    viewingSessionId.value = sessionId
    if (sessionId && messagesBySession.value[sessionId]) harness.touchTranscript(sessionId)
    harness.trimInactiveTranscripts()
    markViewedSessionRead()
  }

  /**
   * Mark the shown session read while the user can see it. A run that
   * finishes in a hidden tab stays unread until the tab is visible again.
   */
  function markViewedSessionRead(): void {
    const sessionId = viewingSessionId.value
    if (!sessionId || document.visibilityState !== 'visible') return
    const session = sessions.value.find((row) => row.id === sessionId)
    if (shouldMarkViewedSessionRead(session)) void markSessionRead(sessionId)
  }

  /** Clear the session's marks at once; persist them and roll back if the server refuses. */
  function startReadFlight(sessionId: string, force: boolean): Promise<boolean> {
    const session = sessions.value.find((row) => row.id === sessionId)
    const conversationStore = useHarnessConversationStore()
    const conv = conversationStore.conversations.find((row) => row.session_id === sessionId)
    const needsPersist = force || hasUnreadMarks(session, conv)
    const previous = { unread: session?.unread ?? false, manual: session?.manual_unread ?? false }
    if (session) {
      session.unread = false
      session.manual_unread = false
    }
    const flight = (async () => {
      const persisted = !needsPersist || (await conversationStore.markAsRead(sessionId, true))
      if (!persisted && session && sessions.value.includes(session)) {
        session.unread = previous.unread
        session.manual_unread = previous.manual
      }
      return persisted
    })().finally(() => {
      if (readFlights.get(sessionId) === flight) readFlights.delete(sessionId)
    })
    readFlights.set(sessionId, flight)
    return flight
  }

  async function markSessionRead(sessionId: string, force = false): Promise<void> {
    const existing = readFlights.get(sessionId)
    if (!existing) {
      await startReadFlight(sessionId, force)
      return
    }
    const persisted = await existing
    // A forced mark retries once the running one could not persist.
    if (force && !persisted) await markSessionRead(sessionId, true)
  }

  return { setActiveSession, setViewingSession, markViewedSessionRead, markSessionRead }
}

/** User-initiated turn requests, so a run this client started is not loaded twice. */
function createUserTurnTracking(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession, userTurnRequests } = state

  /** Mark a user-initiated turn request so the matching busy event skips its own fetch. */
  async function trackUserTurn<T>(sessionId: string, request: () => Promise<T>): Promise<T> {
    userTurnRequests.set(sessionId, (userTurnRequests.get(sessionId) ?? 0) + 1)
    try {
      return await request()
    } finally {
      const remaining = (userTurnRequests.get(sessionId) ?? 1) - 1
      if (remaining > 0) userTurnRequests.set(sessionId, remaining)
      else userTurnRequests.delete(sessionId)
    }
  }

  /**
   * A run can start without this client asking for it (the follow-up of a
   * queued steer, another tab, a schedule). Load the transcript when the
   * user message that opened the run is unknown locally.
   */
  async function ensureUserTurnLoaded(sessionId: string, userMessageId: string): Promise<void> {
    if (userTurnRequests.has(sessionId) || harness.isDiscardedMessage(sessionId, userMessageId))
      return
    if (!sessions.value.some((item) => item.id === sessionId)) return
    const messages = messagesBySession.value[sessionId] ?? []
    if (messages.some((message) => message.id === userMessageId)) return
    await harness.fetchParts(sessionId)
  }

  return { trackUserTurn, ensureUserTurnLoaded }
}

/** A prompt the server rejected leaves the transcript; its text goes back to the composer. */
function dropOptimisticPrompt(state: HarnessState, sessionId: string, promptId: string): void {
  const messages = state.messagesBySession.value[sessionId]
  if (!messages) return
  const next = withoutOptimisticPrompt(messages, promptId)
  if (next !== messages) state.messagesBySession.value[sessionId] = next
}

/** New chats and user turns, shown optimistically until the server has them. */
function createTurns(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession, pendingPrompts } = state

  function clearPendingPrompt(workspaceId: string, promptId: string): void {
    if (pendingPrompts.value[workspaceId]?.id === promptId) {
      pendingPrompts.value = omitKeys(pendingPrompts.value, workspaceId)
    }
  }

  async function createSession(draft: NewChatDraft): Promise<HarnessSession | null> {
    const { workspaceId, prompt, mode, model, skillIds, reasoningEffort, harnessId } = draft
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) return null
    const notifications = useNotificationStore()
    // The new chat shows its prompt while the server creates it.
    const optimistic = createOptimisticPrompt({
      sessionId: '',
      content: prompt,
      skillIds,
      harnessId,
    })
    pendingPrompts.value[workspaceId] = optimistic
    try {
      const session = await createHarnessSession(workspaceId, {
        prompt,
        mode,
        model,
        agent_name: mode,
        skill_ids: skillIds,
        reasoning_effort: reasoningEffort,
        harness_id: harnessId,
      })
      sessions.value.unshift(session)
      harness.setActiveSession(session.id)
      messagesBySession.value[session.id] = [{ ...optimistic, session_id: session.id }]
      clearPendingPrompt(workspaceId, optimistic.id)
      await harness.fetchParts(session.id)
      recordComposerModelUsage(session, model)
      return session
    } catch (e: unknown) {
      notifications.error('Prompt failed', errorMessage(e))
      return null
    } finally {
      clearPendingPrompt(workspaceId, optimistic.id)
    }
  }

  async function sendMessageRequest(
    sessionId: string,
    prompt: string,
    options: SendOptions,
  ): Promise<boolean> {
    if (harness.sessionTransitioning(sessionId)) return false
    const notifications = useNotificationStore()
    const previousSession = sessions.value.find((item) => item.id === sessionId)
    // The prompt shows at once. The send endpoint persists the user and the
    // fresh assistant before returning; the snapshot fetched then hands the
    // prompt over to the server's copy (never to an identical older prompt).
    const optimistic = createOptimisticPrompt({
      sessionId,
      content: prompt,
      skillIds: options.skillIds,
      harnessId: previousSession?.harness_id,
    })
    harness.messagesFor(sessionId).push(optimistic)
    try {
      const session = await sendHarnessMessage(sessionId, harnessMessageIn(prompt, options))
      harness.upsertSession(session)
      await harness.fetchParts(sessionId)
      recordComposerModelUsage(session, options.model ?? '')
      return true
    } catch (e: unknown) {
      dropOptimisticPrompt(state, sessionId, optimistic.id)
      notifications.error('Prompt failed', errorMessage(e))
      return false
    }
  }

  /** Send a follow-up message; resolves `true` once the server accepted it. */
  function sendMessage(
    sessionId: string,
    prompt: string,
    options: SendOptions = {},
  ): Promise<boolean> {
    return harness.trackUserTurn(sessionId, () => sendMessageRequest(sessionId, prompt, options))
  }

  return { createSession, sendMessage }
}

/** Reruns and copies of a transcript: edited prompts and forks. */
function createRewrites(harness: HarnessActions) {
  /** Copy through an assistant answer, or the full session, without starting a run. */
  async function forkSession(
    sessionId: string,
    messageId?: string,
  ): Promise<HarnessSession | null> {
    if (harness.sessionTransitioning(sessionId)) return null
    const notifications = useNotificationStore()
    try {
      const session = await forkHarnessSession(
        sessionId,
        messageId ? { message_id: messageId } : {},
      )
      harness.upsertSession(session)
      harness.setActiveSession(session.id)
      await harness.fetchParts(session.id)
      void useHarnessConversationStore().fetchConversations()
      return session
    } catch (e: unknown) {
      notifications.error('Fork failed', errorMessage(e))
      return null
    }
  }

  /**
   * Rerun from an edited prompt. The shared timeline shows the new text at once
   * and keeps the replaced turns out; a rejected edit restores them.
   */
  async function editMessage(
    sessionId: string,
    messageId: string,
    prompt: string,
    options: SendOptions = {},
  ): Promise<void> {
    if (harness.sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    await harness.trackUserTurn(sessionId, async () => {
      try {
        const session = await harness.timeline.edit(
          sessionId,
          messageId,
          definedProps({ content: prompt, skillIds: options.skillIds }),
          () => editHarnessMessage(sessionId, messageId, harnessMessageIn(prompt, options)),
        )
        harness.upsertSession(session)
        await harness.fetchParts(sessionId)
        recordComposerModelUsage(session, options.model ?? '')
      } catch (e: unknown) {
        if (e instanceof ApiRequestError && e.status === 409) {
          notifications.error('Agent is running — stop it before editing this message.', e.message)
          return
        }
        notifications.error('Edit failed', errorMessage(e))
      }
    })
  }

  return { forkSession, editMessage }
}

/** Session settings and lifecycle: title, mode, deletion and stopping the run. */
function createSessionEdits(state: HarnessState, harness: HarnessActions) {
  const { sessions, messagesBySession, queuedSteers, stoppingSessionIds, activeSessionId } = state

  /** Apply a session update unless the workspace is transitioning; failures become toasts. */
  async function updateSession(
    sessionId: string,
    failure: string,
    request: () => Promise<HarnessSession>,
  ): Promise<void> {
    if (harness.sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    try {
      harness.upsertSession(await request())
    } catch (e: unknown) {
      notifications.error(failure, errorMessage(e))
    }
  }

  async function renameSession(sessionId: string, title: string): Promise<void> {
    await updateSession(sessionId, 'Rename failed', () => patchHarnessSession(sessionId, { title }))
  }

  async function updateSessionMode(sessionId: string, mode: HarnessSessionMode): Promise<void> {
    await updateSession(sessionId, 'Mode change failed', () => setSessionMode(sessionId, mode))
  }

  async function removeSession(sessionId: string): Promise<void> {
    if (harness.sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    try {
      await deleteHarnessSession(sessionId)
      harness.invalidatePartDetails(sessionId, true)
      harness.forgetTranscript(sessionId)
      sessions.value = sessions.value.filter((session) => session.id !== sessionId)
      if (activeSessionId.value === sessionId) harness.setActiveSession(null)
    } catch (e: unknown) {
      notifications.error('Delete failed', errorMessage(e))
    }
  }

  /**
   * Stop the running turn. The server drops queued steers on abort; the texts
   * that were queued (and not delivered meanwhile) are returned so the
   * composer can restore them. Resolves empty when the abort failed.
   */
  async function abortSession(sessionId: string): Promise<string[]> {
    if (harness.sessionTransitioning(sessionId) || stoppingSessionIds.value.includes(sessionId))
      return []
    const notifications = useNotificationStore()
    const queued = [...(queuedSteers.value[sessionId] ?? [])]
    stoppingSessionIds.value = [...stoppingSessionIds.value, sessionId]
    try {
      harness.upsertSession(await abortHarnessSession(sessionId))
      if (queuedSteers.value[sessionId]) harness.setQueuedSteers(sessionId, [])
      const messages = messagesBySession.value[sessionId] ?? []
      return queued
        .filter((steer) => !hasDeliveredSteer(messages, steer.id))
        .map((steer) => steer.content)
    } catch (e: unknown) {
      notifications.error('Abort failed', errorMessage(e))
      return []
    } finally {
      stoppingSessionIds.value = stoppingSessionIds.value.filter((id) => id !== sessionId)
    }
  }

  return { renameSession, removeSession, updateSessionMode, abortSession }
}

/** Answers to permission and question gates, and dismissed run notices. */
function createGateAnswers(state: HarnessState, harness: HarnessActions) {
  const { messagesBySession, pendingPermissions, pendingQuestions, activeSessionId } = state
  const { dismissedNoticeIds } = state

  /**
   * Navigation may reset pending state or switch accounts while the answer is
   * in flight: only the same identity's still-pending request is removed.
   */
  function stillPending(
    request: HarnessQuestionRequest,
    identity: { userId: number | undefined; organizationId: string | null },
  ): boolean {
    const auth = useAuthStore()
    const current = pendingQuestions.value[request.request_id]
    return (
      auth.user?.id === identity.userId &&
      auth.activeOrganizationId === identity.organizationId &&
      current?.session_id === request.session_id &&
      current.workspace_id === request.workspace_id
    )
  }

  async function resolveQuestion(
    sessionId: string,
    requestId: string,
    answers: string[],
    reject = false,
  ): Promise<void> {
    if (harness.sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    const request = pendingQuestions.value[requestId]
    if (!request) return
    const auth = useAuthStore()
    const identity = { userId: auth.user?.id, organizationId: auth.activeOrganizationId }
    try {
      await resolveHarnessQuestion(sessionId, requestId, { answers, reject })
      clearQuestionInputCache(identity, request)
      if (stillPending(request, identity)) {
        pendingQuestions.value = omitKeys(pendingQuestions.value, requestId)
      }
    } catch (e: unknown) {
      notifications.error('Question failed', errorMessage(e))
    }
  }

  async function resolvePermission(
    sessionId: string,
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    if (harness.sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    const request = pendingPermissions.value[requestId]
    if (!request) return
    try {
      const outcome = await resolveHarnessPermission(sessionId, request, response)
      harness.handlePermissionResolved(requestId, outcome.decision)
    } catch (e: unknown) {
      notifications.error('Permission failed', errorMessage(e))
    }
  }

  async function dismissNotice(messageId: string): Promise<void> {
    const sessionId = activeSessionId.value
    dismissedNoticeIds.value = { ...dismissedNoticeIds.value, [messageId]: true }
    const message = sessionId
      ? (messagesBySession.value[sessionId] ?? []).find((item) => item.id === messageId)
      : undefined
    if (message) message.notice_dismissed_at = new Date().toISOString()
    if (!sessionId) return
    // Local `local-user-*` ids never exist on the server; the local cache covers them.
    if (messageId.startsWith('local-')) return
    try {
      await dismissHarnessNotice(sessionId, messageId)
    } catch (e: unknown) {
      dismissedNoticeIds.value = omitKeys(dismissedNoticeIds.value, messageId)
      if (message) message.notice_dismissed_at = null
      useNotificationStore().error('Dismiss failed', errorMessage(e))
    }
  }

  return { resolveQuestion, resolvePermission, dismissNotice }
}

export function createSessions(state: HarnessState, harness: HarnessActions) {
  return {
    ...createSessionList(state, harness),
    ...createSessionRows(state),
    ...createSelection(state, harness),
    ...createUserTurnTracking(state, harness),
    ...createTurns(state, harness),
    ...createRewrites(harness),
    ...createSessionEdits(state, harness),
    ...createGateAnswers(state, harness),
  }
}
