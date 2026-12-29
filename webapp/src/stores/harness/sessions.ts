/** User actions on harness sessions: selection, turns, edits and gate answers. */

import type {
  HarnessPermissionResponse,
  HarnessQuestionRequest,
  HarnessMessage,
  HarnessSession,
  HarnessSessionMode,
} from '@opencuria/chat-core/harness'
import { shouldMarkViewedSessionRead } from '@opencuria/chat-core/harnessReadState'
import {
  createOptimisticPrompt,
  isStoredPrompt,
  withoutOptimisticPrompt,
} from '@opencuria/chat-core/optimisticPrompts'
import type { WithdrawalOutcome } from '@opencuria/chat-core/withdrawnMessages'
import { ApiRequestError, isRefused, unlessSent } from '@opencuria/client/api'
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
import { chatDrafts } from '@/lib/chatDrafts'
import { clearQuestionInputCache } from '@/lib/questionInputCache'
import { omitKeys } from '@/lib/records'
import { deliveryError, errorMessage } from '@opencuria/client/failures'
import { definedProps } from '@/lib/utils'
import { recordRecentModelUsage } from '@/services/recentModels'
import { sessionRecentModel } from '@opencuria/chat-core/recentModels'
import { useAuthStore } from '../auth'
import { useHarnessConversationStore } from '../harnessConversations'
import { useNotificationStore } from '../notifications'
import { useUnsentMessageStore, type WrittenMessage } from '../unsentMessages'
import { useWorkspaceStore } from '../workspaces'
import type { NewChatDraft } from '../scheduledChat'
import type { HarnessActions, HarnessState, SendOptions } from './state'
import { harnessMessageIn } from '@opencuria/chat-core/harness'
import { editOf, newChatOf } from '@opencuria/chat-core/unsentMessages'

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
  const { sessions, sessionChanges } = state

  /**
   * Take over a session the server answered with. An answer may come late: that
   * of another workspace does not belong into this list, which returns false.
   */
  function upsertSession(session: HarnessSession): boolean {
    const workspaceId = state.counters.sessionsWorkspace ?? session.workspace_id
    if (session.workspace_id !== workspaceId) return false
    const idx = sessions.value.findIndex((s) => s.id === session.id)
    if (idx === -1) sessions.value.unshift(session)
    else sessions.value[idx] = session
    sessionChanges.set(session.id, session)
    return true
  }

  /** Change a session in a list that is on its way, unless it was deleted. */
  function noteChange(sessionId: string, change: Partial<HarnessSession>): void {
    const noted = sessionChanges.get(sessionId)
    if (noted !== null) sessionChanges.set(sessionId, { ...noted, ...change })
  }

  /** Change a listed session, also in a list that is on its way. */
  function changeSession(session: HarnessSession, change: Partial<HarnessSession>): void {
    Object.assign(session, change)
    noteChange(session.id, change)
  }

  function sessionTransitioning(sessionId: string): boolean {
    const session = sessions.value.find((item) => item.id === sessionId)
    return Boolean(session && useWorkspaceStore().isWorkspaceTransitioning(session.workspace_id))
  }

  /** Nothing is sent while the workspace changes: the composer takes `written` back. */
  function handsBack(sessionId: string, written: WrittenMessage): boolean {
    const isTransitioning = sessionTransitioning(sessionId)
    if (isTransitioning) useUnsentMessageStore().giveBack(sessionId, written)
    return isTransitioning
  }

  return { upsertSession, noteChange, changeSession, sessionTransitioning, handsBack }
}

/** The list the server answered with, brought up to date with what `changes` since. */
function withChanges(
  listed: HarnessSession[],
  previous: HarnessSession[],
  changes: HarnessState['sessionChanges'],
): HarnessSession[] {
  const listedIds = new Set(listed.map(({ id }) => id))
  return [
    // A change with an id is a whole session the server answered with since.
    ...previous.filter(({ id }) => !listedIds.has(id) && changes.get(id)?.id),
    ...listed
      .filter(({ id }) => changes.get(id) !== null)
      .map((session) => ({ ...session, ...changes.get(session.id) })),
  ]
}

/** Take over a listed result; forget sessions that left and a selection that went with them. */
function applySessionList(
  { sessions, sessionChanges, activeSessionId }: HarnessState,
  harness: HarnessActions,
  listed: HarnessSession[],
): void {
  const previous = sessions.value
  const result = withChanges(listed, previous, sessionChanges)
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

/** The workspace's session list: one request per workspace, newer generations win. */
function createSessionList(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    viewingSessionId,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    sessionFetches,
    sessionChanges,
    counters,
  } = state

  /** Another workspace: forget the previous one's list, selection and transcripts. */
  function followWorkspace(workspaceId: string): void {
    if (counters.sessionsWorkspace === workspaceId) return
    const isWorkspaceSwitch = counters.sessionsWorkspace !== null
    counters.sessionsWorkspace = workspaceId
    counters.sessions += 1
    sessionFetches.clear()
    sessions.value = sessions.value.filter((session) => session.workspace_id === workspaceId)
    if (!isWorkspaceSwitch) return
    harness.clearTranscriptCaches()
    harness.setActiveSession(null)
    viewingSessionId.value = null
    // A new workspace needs its own initial load; the chat must not
    // flash the previous workspace's skeleton state.
    sessionsLoaded.value = false
    sessionsLoadedWorkspace.value = null
  }

  function listFlight(workspaceId: string): Promise<boolean> {
    const existing = sessionFetches.get(workspaceId)
    if (existing) return existing
    const generation = ++counters.sessions
    sessionChanges.clear()
    const flight = listHarnessSessions(workspaceId)
      .then((result) => {
        if (generation === counters.sessions) applySessionList(state, harness, result)
        return true
      })
      .catch((e: unknown) => {
        if (generation === counters.sessions) {
          error.value = errorMessage(e, 'Failed to load harness sessions')
        }
        return false
      })
      .finally(() => {
        if (sessionFetches.get(workspaceId) === flight) sessionFetches.delete(workspaceId)
      })
    sessionFetches.set(workspaceId, flight)
    return flight
  }

  /**
   * Load the workspace's list; false when the server did not answer with one. A
   * request on its way is shared, unless its answer may be older than what the
   * list is needed for (`refreshAfterExisting`): then the list is loaded after it.
   */
  async function fetchSessions(
    workspaceId: string,
    refreshAfterExisting = false,
  ): Promise<boolean> {
    followWorkspace(workspaceId)
    const existing = sessionFetches.get(workspaceId)
    if (existing && refreshAfterExisting) {
      const isListed = await existing
      return counters.sessionsWorkspace === workspaceId ? fetchSessions(workspaceId) : isListed
    }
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
    const isListed = await flight
    if (generation !== counters.sessions) return isListed
    if (counters.sessionsWorkspace === workspaceId) {
      sessionsLoaded.value = true
      sessionsLoadedWorkspace.value = workspaceId
    }
    loading.value = false
    return isListed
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
    const previous = {
      unread: session?.unread ?? false,
      manual_unread: session?.manual_unread ?? false,
    }
    if (session) harness.changeSession(session, { unread: false, manual_unread: false })
    const flight = (async () => {
      const persisted = !needsPersist || (await conversationStore.markAsRead(sessionId, true))
      const current = sessions.value.find((row) => row.id === sessionId)
      if (!persisted && session && current) harness.changeSession(current, previous)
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

/** New chats, whose prompt shows until the server has created them. */
function createNewChats(state: HarnessState, harness: HarnessActions) {
  const { messagesBySession, composerChat } = state

  /**
   * The server has created `session` from `draft`. It opens where the user waits
   * for it, with what was typed meanwhile; elsewhere it only joins the list.
   */
  function openCreated(session: HarnessSession, draft: NewChatDraft, prompt: HarnessMessage): void {
    const { workspaceId, harnessId } = draft
    if (!harness.upsertSession(session)) return
    // A repeated request may answer with a chat that is known already.
    messagesBySession.value[session.id] ??= [{ ...prompt, session_id: session.id }]
    if (composerChat.value !== newChatOf(workspaceId)) return
    const typed = { workspaceId, sessionId: null, harnessId }
    chatDrafts.move(
      typed,
      { workspaceId, sessionId: session.id, harnessId: session.harness_id },
      chatDrafts.load(typed),
    )
    harness.setActiveSession(session.id)
  }

  /** Create a chat with its first message; null after an error toast. */
  async function createSession(draft: NewChatDraft): Promise<HarnessSession | null> {
    const { workspaceId, prompt, mode, model, skillIds, reasoningEffort, harnessId } = draft
    const unsent = useUnsentMessageStore()
    const chat = newChatOf(workspaceId)
    if (useWorkspaceStore().isWorkspaceTransitioning(workspaceId)) {
      unsent.giveBack(chat, draft)
      return null
    }
    // The new chat shows its prompt while the server creates it.
    const optimistic = createOptimisticPrompt({
      sessionId: '',
      content: prompt,
      skillIds,
      harnessId,
    })
    const created = unsent.showFirstPrompt(workspaceId, optimistic)
    const answered = unsent.showWhileSending(chat, draft)
    try {
      const session = await unsent.deliver(chat, draft, ({ id }) =>
        createHarnessSession(workspaceId, {
          prompt,
          client_message_id: id,
          mode,
          model,
          agent_name: mode,
          skill_ids: skillIds,
          reasoning_effort: reasoningEffort,
          harness_id: harnessId,
        }),
      )
      openCreated(session, draft, optimistic)
      recordComposerModelUsage(session, model)
      return session
    } catch (e: unknown) {
      useNotificationStore().error('Prompt failed', deliveryError(e))
      return null
    } finally {
      answered()
      created()
    }
  }

  return { createSession }
}

/** User turns, shown optimistically until the server has them. */
function createTurns(state: HarnessState, harness: HarnessActions) {
  /**
   * Post a prompt under `messageId`. It shows at once: the send endpoint stores
   * the user and the fresh assistant message before it answers, and the snapshot
   * loaded then hands the prompt over to the server's copy (never to an identical
   * older one). Resolves with null when the chat had the message already.
   */
  async function postTurn(
    sessionId: string,
    prompt: string,
    options: SendOptions,
    messageId: string,
  ): Promise<HarnessSession | null> {
    const optimistic = createOptimisticPrompt({
      sessionId,
      content: prompt,
      skillIds: options.skillIds,
      harnessId: state.sessions.value.find((item) => item.id === sessionId)?.harness_id,
    })
    harness.messagesFor(sessionId).push(optimistic)
    try {
      const input = harnessMessageIn(prompt, options, messageId)
      const session = await unlessSent(sendHarnessMessage(sessionId, input))
      if (!session) dropOptimisticPrompt(state, sessionId, optimistic.id)
      return session
    } catch (e: unknown) {
      // The answer got lost, but the server's copy is here already.
      if (isStoredPrompt(harness.messagesFor(sessionId), optimistic.id)) return null
      dropOptimisticPrompt(state, sessionId, optimistic.id)
      throw e
    }
  }

  async function sendMessageRequest(
    sessionId: string,
    prompt: string,
    options: SendOptions,
  ): Promise<boolean> {
    const written = { prompt, skillIds: options.skillIds }
    if (harness.handsBack(sessionId, written)) return false
    const unsent = useUnsentMessageStore()
    try {
      const session = await unsent.deliver(sessionId, written, ({ id }) =>
        harness.postTurn(sessionId, prompt, options, id),
      )
      if (session) {
        recordComposerModelUsage(session, options.model ?? '')
        if (!harness.upsertSession(session)) return true
      }
      await harness.fetchParts(sessionId)
      return true
    } catch (e: unknown) {
      useNotificationStore().error('Prompt failed', deliveryError(e))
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

  return { postTurn, sendMessage }
}

function reportEditFailure(error: unknown): void {
  const notifications = useNotificationStore()
  if (error instanceof ApiRequestError && error.status === 409)
    notifications.error('Agent is running — stop it before editing this message.', error.message)
  else notifications.error('Edit failed', deliveryError(error))
}

/** Reruns and copies of a transcript: edited prompts and forks. */
function createRewrites(state: HarnessState, harness: HarnessActions) {
  function isBusy(sessionId: string): boolean {
    return state.sessions.value.some(({ id, status }) => id === sessionId && status === 'busy')
  }

  /**
   * Copy through an assistant answer, or the full session, without starting a
   * run. The copy opens unless the user went to another chat meanwhile.
   */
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
      const isListed = harness.upsertSession(session)
      if (isListed && state.activeSessionId.value === sessionId) {
        harness.setActiveSession(session.id)
        await harness.fetchParts(session.id)
      }
      void useHarnessConversationStore().fetchConversations()
      return session
    } catch (e: unknown) {
      notifications.error('Fork failed', errorMessage(e))
      return null
    }
  }

  /**
   * Rerun from an edited prompt; a running turn is stopped first (the edit card
   * already confirmed discarding it). The shared timeline shows the new text at
   * once and keeps the replaced turns out; a rejected edit restores them, and
   * its text waits for the message's next edit.
   */
  async function editMessage(
    sessionId: string,
    messageId: string,
    prompt: string,
    options: SendOptions = {},
  ): Promise<void> {
    const unsent = useUnsentMessageStore()
    const chat = editOf(sessionId, messageId)
    const edit = definedProps({ content: prompt, skillIds: options.skillIds })
    // Nobody else has the text until the run has stopped.
    const held = unsent.hold(chat, prompt)
    if (harness.sessionTransitioning(sessionId)) {
      held.giveBack()
      return
    }
    await harness.trackUserTurn(sessionId, async () => {
      try {
        if (isBusy(sessionId)) await harness.stopRun(sessionId)
        held.release()
        const session = await unsent.deliver(chat, { prompt }, ({ id }) =>
          harness.timeline.edit(sessionId, messageId, edit, () =>
            editHarnessMessage(sessionId, messageId, harnessMessageIn(prompt, options, id)),
          ),
        )
        recordComposerModelUsage(session, options.model ?? '')
        if (harness.upsertSession(session)) await harness.fetchParts(sessionId)
      } catch (e: unknown) {
        held.giveBack()
        reportEditFailure(e)
      }
    })
  }

  return { forkSession, editMessage }
}

/** Session settings and lifecycle: title, mode, deletion and stopping the run. */
function createSessionEdits(state: HarnessState, harness: HarnessActions) {
  const { sessions, sessionChanges, queuedSteers, stoppingSessionIds, activeSessionId } = state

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
      sessionChanges.set(sessionId, null)
      if (activeSessionId.value === sessionId) harness.setActiveSession(null)
    } catch (e: unknown) {
      notifications.error('Delete failed', errorMessage(e))
    }
  }

  /**
   * Stop the running turn; rejects when it could not. The server drops queued
   * steers with it; what the run did not take goes back to the chat's composer.
   */
  async function stopRun(sessionId: string): Promise<void> {
    const queued = queuedSteers.value[sessionId] ?? []
    const ended = harness.beginStop(sessionId, queued)
    // The answer does not tell what the run took before, and it may be lost.
    let outcome: WithdrawalOutcome = 'unknown'
    stoppingSessionIds.value = [...stoppingSessionIds.value, sessionId]
    try {
      harness.upsertSession(await abortHarnessSession(sessionId))
      if (queuedSteers.value[sessionId]) harness.setQueuedSteers(sessionId, [])
    } catch (e: unknown) {
      if (isRefused(e)) outcome = 'refused'
      throw e
    } finally {
      stoppingSessionIds.value = stoppingSessionIds.value.filter((id) => id !== sessionId)
      ended(outcome)
      harness.settleWithdrawn(sessionId)
    }
  }

  async function abortSession(sessionId: string): Promise<void> {
    if (harness.sessionTransitioning(sessionId) || stoppingSessionIds.value.includes(sessionId))
      return
    try {
      await harness.stopRun(sessionId)
    } catch (e: unknown) {
      useNotificationStore().error('Abort failed', errorMessage(e))
    }
  }

  return { renameSession, removeSession, updateSessionMode, stopRun, abortSession }
}

/** Answers to permission and question gates, and dismissed run notices. */
function createGateAnswers(state: HarnessState, harness: HarnessActions) {
  const { messagesBySession, pendingPermissions, pendingQuestions, settledGates, activeSessionId } =
    state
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
        settledGates.add(requestId)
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
    ...createNewChats(state, harness),
    ...createTurns(state, harness),
    ...createRewrites(state, harness),
    ...createSessionEdits(state, harness),
    ...createGateAnswers(state, harness),
  }
}
