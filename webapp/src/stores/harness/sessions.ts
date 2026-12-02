/** User actions on harness sessions: selection, turns, edits and gate answers. */

import type {
  HarnessId,
  HarnessPermissionResponse,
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
import { recordRecentModelUsage } from '@/services/recentModels'
import { useAuthStore } from '../auth'
import { useHarnessConversationStore } from '../harnessConversations'
import { useNotificationStore } from '../notifications'
import { useWorkspaceStore } from '../workspaces'
import type { HarnessActions, HarnessState, SendOptions } from './state'

/** External defaults are resolved server-side; remember the admitted selection. */
function recordComposerModelUsage(
  session: HarnessSession,
  model: string,
  effort: string,
  harnessId = session.harness_id,
): void {
  recordRecentModelUsage(
    session.model || model,
    session.reasoning_effort ?? effort,
    harnessId,
    session.mode,
  )
}

export function createSessions(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    messagesBySession,
    pendingPermissions,
    pendingQuestions,
    queuedSteers,
    pendingPrompts,
    stoppingSessionIds,
    activeSessionId,
    viewingSessionId,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    dismissedNoticeIds,
    sessionFetches,
    readFlights,
    userTurnRequests,
    counters,
  } = state

  async function fetchSessions(workspaceId: string): Promise<void> {
    if (counters.sessionsWorkspace !== workspaceId) {
      const isWorkspaceSwitch = counters.sessionsWorkspace !== null
      counters.sessionsWorkspace = workspaceId
      counters.sessions += 1
      sessionFetches.clear()
      if (isWorkspaceSwitch) {
        harness.clearTranscriptCaches()
        sessions.value = []
        setActiveSession(null)
        viewingSessionId.value = null
        // A new workspace needs its own initial load; the chat must not
        // flash the previous workspace's skeleton state.
        sessionsLoaded.value = false
        sessionsLoadedWorkspace.value = null
      }
    }
    let flight = sessionFetches.get(workspaceId)
    if (!flight) {
      const generation = ++counters.sessions
      flight = listHarnessSessions(workspaceId)
        .then((result) => {
          if (generation !== counters.sessions) return
          const previous = sessions.value
          sessions.value = result
          const sessionIds = new Set(result.map((session) => session.id))
          for (const session of previous) {
            if (!sessionIds.has(session.id)) harness.forgetTranscript(session.id)
          }
          if (
            activeSessionId.value &&
            !result.some((session) => session.id === activeSessionId.value) &&
            previous.some((session) => session.id === activeSessionId.value)
          )
            setActiveSession(null)
        })
        .catch((e: unknown) => {
          if (generation === counters.sessions) {
            error.value = e instanceof Error ? e.message : 'Failed to load harness sessions'
          }
        })
        .finally(() => {
          if (sessionFetches.get(workspaceId) === flight) sessionFetches.delete(workspaceId)
        })
      sessionFetches.set(workspaceId, flight)
    }
    const generation = counters.sessions
    // `loading` gates the chat skeleton: only the very first workspace
    // load may show it. Same-workspace refreshes (e.g. subagent start
    // calling fetchSessions) must never hide rendered chat behind
    // skeletons.
    const isInitialLoad =
      sessionsLoadedWorkspace.value !== workspaceId && messagesForAnySessionEmpty()
    if (isInitialLoad) loading.value = true
    error.value = null
    await flight
    if (generation === counters.sessions) {
      if (counters.sessionsWorkspace === workspaceId) {
        sessionsLoaded.value = true
        sessionsLoadedWorkspace.value = workspaceId
      }
      loading.value = false
    }
  }

  function messagesForAnySessionEmpty(): boolean {
    if (activeSessionId.value) {
      return (messagesBySession.value[activeSessionId.value] ?? []).length === 0
    }
    return Object.keys(messagesBySession.value).length === 0
  }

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

  async function markSessionRead(sessionId: string, force = false): Promise<void> {
    const existing = readFlights.get(sessionId)
    if (existing) {
      if (!force) {
        await existing
        return
      }
      const persisted = await existing
      if (!persisted) await markSessionRead(sessionId, true)
      return
    }
    const session = sessions.value.find((row) => row.id === sessionId)
    const conversationStore = useHarnessConversationStore()
    const conv = conversationStore.conversations.find((row) => row.session_id === sessionId)
    const needsPersist = Boolean(
      force || session?.unread || session?.manual_unread || conv?.unread || conv?.manual_unread,
    )
    const previousUnread = session?.unread ?? false
    const previousManualUnread = session?.manual_unread ?? false
    if (session) {
      session.unread = false
      session.manual_unread = false
    }
    const flight = (async () => {
      const persisted = !needsPersist || (await conversationStore.markAsRead(sessionId, true))
      if (!persisted && session && sessions.value.includes(session)) {
        session.unread = previousUnread
        session.manual_unread = previousManualUnread
      }
      return persisted
    })().finally(() => {
      if (readFlights.get(sessionId) === flight) readFlights.delete(sessionId)
    })
    readFlights.set(sessionId, flight)
    await flight
  }

  function sessionTransitioning(sessionId: string): boolean {
    const session = sessions.value.find((item) => item.id === sessionId)
    return Boolean(session && useWorkspaceStore().isWorkspaceTransitioning(session.workspace_id))
  }

  async function createSession(
    workspaceId: string,
    prompt: string,
    mode: HarnessSessionMode,
    model: string,
    skillIds: string[] = [],
    reasoningEffort = '',
    harnessId: HarnessId = 'native',
  ): Promise<HarnessSession | null> {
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
      setActiveSession(session.id)
      messagesBySession.value[session.id] = [{ ...optimistic, session_id: session.id }]
      clearPendingPrompt(workspaceId, optimistic.id)
      await harness.fetchParts(session.id)
      recordComposerModelUsage(session, model, reasoningEffort, harnessId)
      return session
    } catch (e: unknown) {
      notifications.error('Prompt failed', e instanceof Error ? e.message : 'Unknown error')
      return null
    } finally {
      clearPendingPrompt(workspaceId, optimistic.id)
    }
  }

  function clearPendingPrompt(workspaceId: string, promptId: string): void {
    if (pendingPrompts.value[workspaceId]?.id === promptId) delete pendingPrompts.value[workspaceId]
  }

  /** A prompt the server rejected leaves the transcript; its text goes back to the composer. */
  function dropOptimisticPrompt(sessionId: string, promptId: string): void {
    const messages = messagesBySession.value[sessionId]
    if (!messages) return
    const next = withoutOptimisticPrompt(messages, promptId)
    if (next !== messages) messagesBySession.value[sessionId] = next
  }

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

  /** Send a follow-up message; resolves `true` once the server accepted it. */
  function sendMessage(
    sessionId: string,
    prompt: string,
    options: SendOptions = {},
  ): Promise<boolean> {
    return trackUserTurn(sessionId, () => sendMessageRequest(sessionId, prompt, options))
  }

  async function sendMessageRequest(
    sessionId: string,
    prompt: string,
    options: SendOptions,
  ): Promise<boolean> {
    if (sessionTransitioning(sessionId)) return false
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
      const session = await sendHarnessMessage(sessionId, {
        prompt,
        mode: options.mode,
        model: options.model,
        skill_ids: options.skillIds,
        reasoning_effort: options.reasoningEffort,
      })
      upsertSession(session)
      await harness.fetchParts(sessionId)
      recordComposerModelUsage(
        session,
        options.model ?? '',
        options.reasoningEffort ?? '',
        session.harness_id,
      )
      return true
    } catch (e: unknown) {
      dropOptimisticPrompt(sessionId, optimistic.id)
      notifications.error('Prompt failed', e instanceof Error ? e.message : 'Unknown error')
      return false
    }
  }

  async function renameSession(sessionId: string, title: string): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    try {
      const updated = await patchHarnessSession(sessionId, { title })
      upsertSession(updated)
    } catch (e: unknown) {
      notifications.error('Rename failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  async function removeSession(sessionId: string): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    try {
      await deleteHarnessSession(sessionId)
      harness.invalidatePartDetails(sessionId, true)
      harness.forgetTranscript(sessionId)
      sessions.value = sessions.value.filter((session) => session.id !== sessionId)
      if (activeSessionId.value === sessionId) {
        setActiveSession(null)
      }
    } catch (e: unknown) {
      notifications.error('Delete failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  async function updateSessionMode(sessionId: string, mode: HarnessSessionMode): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    try {
      const updated = await setSessionMode(sessionId, mode)
      upsertSession(updated)
    } catch (e: unknown) {
      notifications.error('Mode change failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  /**
   * Stop the running turn. The server drops queued steers on abort; the texts
   * that were queued (and not delivered meanwhile) are returned so the
   * composer can restore them. Resolves empty when the abort failed.
   */
  async function abortSession(sessionId: string): Promise<string[]> {
    if (sessionTransitioning(sessionId) || stoppingSessionIds.value.includes(sessionId)) return []
    const notifications = useNotificationStore()
    const queued = [...(queuedSteers.value[sessionId] ?? [])]
    stoppingSessionIds.value = [...stoppingSessionIds.value, sessionId]
    try {
      const session = await abortHarnessSession(sessionId)
      upsertSession(session)
      if (queuedSteers.value[sessionId]) harness.setQueuedSteers(sessionId, [])
      const messages = messagesBySession.value[sessionId] ?? []
      return queued
        .filter((steer) => !hasDeliveredSteer(messages, steer.id))
        .map((steer) => steer.content)
    } catch (e: unknown) {
      notifications.error('Abort failed', e instanceof Error ? e.message : 'Unknown error')
      return []
    } finally {
      stoppingSessionIds.value = stoppingSessionIds.value.filter((id) => id !== sessionId)
    }
  }

  /** Copy through an assistant answer, or the full session, without starting a run. */
  async function forkSession(
    sessionId: string,
    messageId?: string,
  ): Promise<HarnessSession | null> {
    if (sessionTransitioning(sessionId)) return null
    const notifications = useNotificationStore()
    try {
      const session = await forkHarnessSession(
        sessionId,
        messageId ? { message_id: messageId } : {},
      )
      upsertSession(session)
      setActiveSession(session.id)
      await harness.fetchParts(session.id)
      void useHarnessConversationStore().fetchConversations()
      return session
    } catch (e: unknown) {
      notifications.error('Fork failed', e instanceof Error ? e.message : 'Unknown error')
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
    options: {
      mode?: HarnessSessionMode
      model?: string
      skillIds?: string[]
      reasoningEffort?: string
    } = {},
  ): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    await trackUserTurn(sessionId, async () => {
      try {
        const session = await harness.timeline.edit(
          sessionId,
          messageId,
          { content: prompt, skillIds: options.skillIds },
          () =>
            editHarnessMessage(sessionId, messageId, {
              prompt,
              mode: options.mode,
              model: options.model,
              skill_ids: options.skillIds,
              reasoning_effort: options.reasoningEffort,
            }),
        )
        upsertSession(session)
        await harness.fetchParts(sessionId)
        recordComposerModelUsage(session, options.model ?? '', options.reasoningEffort ?? '')
      } catch (e: unknown) {
        if (e instanceof ApiRequestError && e.status === 409) {
          notifications.error('Agent is running — stop it before editing this message.', e.message)
          return
        }
        notifications.error('Edit failed', e instanceof Error ? e.message : 'Unknown error')
      }
    })
  }

  function upsertSession(session: HarnessSession): void {
    const idx = sessions.value.findIndex((s) => s.id === session.id)
    if (idx === -1) {
      sessions.value.unshift(session)
    } else {
      sessions.value[idx] = session
    }
  }

  async function resolveQuestion(
    sessionId: string,
    requestId: string,
    answers: string[],
    reject = false,
  ): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    const request = pendingQuestions.value[requestId]
    if (!request) return
    const auth = useAuthStore()
    const identity = { userId: auth.user?.id, organizationId: auth.activeOrganizationId }
    try {
      await resolveHarnessQuestion(sessionId, requestId, answers, reject)
      // Navigation may reset pending state or switch accounts while the POST is in flight.
      clearQuestionInputCache(identity, request)
      if (
        auth.user?.id === identity.userId &&
        auth.activeOrganizationId === identity.organizationId &&
        pendingQuestions.value[requestId]?.session_id === request.session_id &&
        pendingQuestions.value[requestId]?.workspace_id === request.workspace_id
      )
        delete pendingQuestions.value[requestId]
    } catch (e: unknown) {
      notifications.error('Question failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  async function resolvePermission(
    sessionId: string,
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    if (sessionTransitioning(sessionId)) return
    const notifications = useNotificationStore()
    const request = pendingPermissions.value[requestId]
    if (!request) return
    try {
      const outcome = await resolveHarnessPermission(sessionId, request, response)
      harness.handlePermissionResolved(requestId, outcome.decision)
    } catch (e: unknown) {
      notifications.error('Permission failed', e instanceof Error ? e.message : 'Unknown error')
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
      const next = { ...dismissedNoticeIds.value }
      delete next[messageId]
      dismissedNoticeIds.value = next
      if (message) message.notice_dismissed_at = null
      const notifications = useNotificationStore()
      notifications.error('Dismiss failed', e instanceof Error ? e.message : 'Unknown error')
    }
  }

  return {
    fetchSessions,
    setActiveSession,
    setViewingSession,
    markViewedSessionRead,
    markSessionRead,
    sessionTransitioning,
    createSession,
    trackUserTurn,
    ensureUserTurnLoaded,
    sendMessage,
    renameSession,
    removeSession,
    updateSessionMode,
    abortSession,
    forkSession,
    editMessage,
    upsertSession,
    resolveQuestion,
    resolvePermission,
    dismissNotice,
  }
}
