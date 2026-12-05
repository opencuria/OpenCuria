/** Transcript caches of the harness store: loading, detail hydration and eviction. */

import { toRaw } from 'vue'

import type { HarnessMessage } from '@opencuria/chat-core/harness'
import {
  ChatTimelineController,
  StaleChatRequestError,
} from '@opencuria/chat-core/chatTimelineController'
import {
  collectDescendantSessionIds,
  collectRunningChildSessionIds,
} from '@opencuria/chat-core/harnessSubtaskActivity'
import { getHarnessPart, listHarnessParts, listHarnessTodos } from '@/services/harness.api'
import { pruneQuestionInputCaches } from '@/lib/questionInputCache'
import { useAuthStore } from '../auth'
import { useNotificationStore } from '../notifications'
import type { HarnessActions, HarnessState } from './state'

export function createTranscripts(state: HarnessState, harness: HarnessActions) {
  const {
    sessions,
    messagesBySession,
    todosBySession,
    pendingPermissions,
    pendingQuestions,
    queuedSteers,
    scheduledMessages,
    pendingPrompts,
    activeSessionId,
    viewingSessionId,
    dismissedNoticeIds,
    todoFetches,
    detailErrors,
    todoGenerations,
    readFlights,
    steerRevisions,
    scheduledRevisions,
    counters,
  } = state

  function messagesFor(sessionId: string): HarnessMessage[] {
    if (!messagesBySession.value[sessionId]) {
      messagesBySession.value[sessionId] = []
    }
    return messagesBySession.value[sessionId]
  }

  /** Keep Vue row references reactive while the shared controller replaces snapshots. */
  function publishTranscript(sessionId: string, messages: HarnessMessage[]): void {
    const current = new Map(
      (messagesBySession.value[sessionId] ?? []).map((message) => [message.id, message]),
    )
    messagesBySession.value[sessionId] = messages.map((message) => {
      const existing = current.get(message.id)
      if (!existing || existing === message) return message
      const parts = new Map(existing.parts.map((part) => [part.id, part]))
      const publishedParts = message.parts.map((part) => {
        const previous = parts.get(part.id)
        return previous ? Object.assign(previous, part) : part
      })
      return Object.assign(existing, message, { parts: publishedParts })
    })
  }

  const timeline = new ChatTimelineController({
    load: (sessionId) => listHarnessParts(sessionId),
    loadDetail: getHarnessPart,
    read: (sessionId) => messagesBySession.value[sessionId],
    write: publishTranscript,
    sessions: () => sessions.value,
    retainedSessionIds: retainedTranscriptSessionIds,
    forget: forgetTranscript,
    unwrap: toRaw,
    onError: (cause) => {
      useNotificationStore().error(
        'Failed to load messages',
        cause instanceof Error ? cause.message : 'Unknown error',
      )
    },
  })

  function touchTranscript(sessionId: string, recalculateBytes = false): void {
    timeline.touch(sessionId, recalculateBytes)
  }

  /** Selected, viewed, gated and todo-loading sessions; the timeline owns the policy. */
  function retainedTranscriptSessionIds(): (string | null)[] {
    return [
      activeSessionId.value,
      viewingSessionId.value,
      ...Object.values(pendingPermissions.value).map((request) => request.session_id),
      ...Object.values(pendingQuestions.value).map((request) => request.session_id),
      ...todoFetches.keys(),
    ]
  }

  function invalidatePartFetches(sessionId: string): void {
    timeline.invalidate(sessionId)
  }

  function forgetTranscript(sessionId: string): void {
    timeline.forget(sessionId)
    invalidatePartFetches(sessionId)
    todoGenerations.set(sessionId, (todoGenerations.get(sessionId) ?? 0) + 1)
    todoFetches.delete(sessionId)
    const errors = { ...detailErrors.value }
    for (const key of Object.keys(errors)) {
      if (key.startsWith(`${sessionId}:`)) delete errors[key]
    }
    detailErrors.value = errors
    const dismissed = { ...dismissedNoticeIds.value }
    for (const message of messagesBySession.value[sessionId] ?? []) {
      delete dismissed[message.id]
    }
    dismissedNoticeIds.value = dismissed
    delete messagesBySession.value[sessionId]
    delete todosBySession.value[sessionId]
    delete queuedSteers.value[sessionId]
    steerRevisions.delete(sessionId)
    delete scheduledMessages.value[sessionId]
    scheduledRevisions.delete(sessionId)
  }

  function trimInactiveTranscripts(): void {
    timeline.trim()
  }

  /** Clear transcript caches and invalidate all outstanding session fetches. */
  function clearTranscriptCaches(): void {
    const todoSessionIds = new Set([...todoGenerations.keys(), ...todoFetches.keys()])
    for (const sessionId of todoSessionIds) {
      todoGenerations.set(sessionId, (todoGenerations.get(sessionId) ?? 0) + 1)
    }
    timeline.clear()
    todoFetches.clear()
    detailErrors.value = {}
    messagesBySession.value = {}
    todosBySession.value = {}
    pendingPermissions.value = {}
    pendingQuestions.value = {}
    queuedSteers.value = {}
    steerRevisions.clear()
    scheduledMessages.value = {}
    scheduledRevisions.clear()
    pendingPrompts.value = {}
    dismissedNoticeIds.value = {}
    readFlights.clear()
  }

  function pinPartDetail(sessionId: string, partId: string, pinned: boolean): void {
    timeline.pinDetail(sessionId, partId, pinned)
  }

  function invalidatePartDetails(sessionId: string, clear = false): void {
    timeline.invalidateDetails(sessionId, clear, clear)
  }

  async function fetchPartDetail(sessionId: string, partId: string): Promise<boolean> {
    const part = messagesBySession.value[sessionId]
      ?.flatMap((message) => message.parts)
      .find((item) => item.id === partId)
    if (!part || part.detail_loaded) return Boolean(part?.detail_loaded)
    if (part.state === 'pending' || part.state === 'running') return false
    const selection = counters.activeSelection
    const generation = timeline.generation(sessionId)
    const isCurrent = () =>
      activeSessionId.value === sessionId &&
      selection === counters.activeSelection &&
      generation === timeline.generation(sessionId) &&
      sessions.value.some((session) => session.id === sessionId)
    const key = `${sessionId}:${partId}`
    try {
      await timeline.requestDetail(sessionId, partId, { context: String(selection), isCurrent })
      const errors = { ...detailErrors.value }
      delete errors[key]
      detailErrors.value = errors
      return true
    } catch (cause) {
      if (!isCurrent() || cause instanceof StaleChatRequestError) return false
      detailErrors.value = {
        ...detailErrors.value,
        [key]: cause instanceof Error ? cause.message : 'Failed to load part details',
      }
      throw cause
    }
  }

  async function fetchParts(
    sessionId: string,
    hydrateChildren = true,
    refreshAfterExisting = false,
  ): Promise<void> {
    await timeline.fetch(sessionId, {
      variant: String(hydrateChildren),
      refreshAfterExisting,
      prepare: () => {
        const auth = useAuthStore()
        const identity = { userId: auth.user?.id, organizationId: auth.activeOrganizationId }
        const steerRevision = steerRevisions.get(sessionId) ?? 0
        const scheduledRevision = scheduledRevisions.get(sessionId) ?? 0
        const knownGateIds = new Set([
          ...Object.keys(pendingPermissions.value),
          ...Object.keys(pendingQuestions.value),
        ])
        return async (response) => {
          // Pending gates are listed for this session and all descendants, so
          // the response also settles subagent gates resolved while offline.
          const scope = new Set(collectDescendantSessionIds(sessionId, sessions.value))
          const settled = (id: string, request: { session_id: string } | undefined) =>
            knownGateIds.has(id) && !!request && scope.has(request.session_id)
          const nextPermissions = { ...pendingPermissions.value }
          for (const id of Object.keys(nextPermissions)) {
            if (settled(id, nextPermissions[id])) delete nextPermissions[id]
          }
          for (const request of response.permissions) {
            nextPermissions[request.request_id] = { ...request, status: 'pending' }
          }
          pendingPermissions.value = nextPermissions
          const nextQuestions = { ...pendingQuestions.value }
          for (const id of Object.keys(nextQuestions)) {
            if (settled(id, nextQuestions[id])) delete nextQuestions[id]
          }
          for (const request of response.questions) {
            nextQuestions[request.request_id] = { ...request, status: 'pending' }
          }
          pendingQuestions.value = nextQuestions
          for (const scopedSessionId of scope) {
            pruneQuestionInputCaches(
              identity,
              { workspace_id: response.session.workspace_id, session_id: scopedSessionId },
              Object.keys(nextQuestions),
            )
          }
          // A socket snapshot that landed while this request was in flight is
          // newer than the response.
          if ((steerRevisions.get(sessionId) ?? 0) === steerRevision) {
            harness.setQueuedSteers(sessionId, response.steers)
          }
          if ((scheduledRevisions.get(sessionId) ?? 0) === scheduledRevision) {
            harness.setScheduledMessages(sessionId, response.scheduled_messages)
          }
          if (hydrateChildren) {
            const childIds = collectRunningChildSessionIds(messagesBySession.value[sessionId] ?? [])
            await Promise.all(childIds.map((childId) => fetchParts(childId, false)))
          }
        }
      },
    })
  }

  async function refreshPartsAfterIdle(sessionId: string): Promise<void> {
    await fetchParts(sessionId, true, true)
  }

  async function fetchTodos(sessionId: string): Promise<void> {
    let flight = todoFetches.get(sessionId)
    if (!flight) {
      const generation = (todoGenerations.get(sessionId) ?? 0) + 1
      todoGenerations.set(sessionId, generation)
      flight = listHarnessTodos(sessionId)
        .then((todos) => {
          if (todoGenerations.get(sessionId) === generation) todosBySession.value[sessionId] = todos
        })
        .catch(() => {
          if (todoGenerations.get(sessionId) === generation) todosBySession.value[sessionId] = []
        })
        .finally(() => {
          if (todoFetches.get(sessionId) === flight) {
            todoFetches.delete(sessionId)
            trimInactiveTranscripts()
          }
        })
      todoFetches.set(sessionId, flight)
    }
    await flight
  }

  /** A turn an edit replaced; its late events must not bring it back. */
  function isDiscardedMessage(sessionId: string, messageId?: string): boolean {
    return timeline.isDiscarded(sessionId, messageId)
  }

  return {
    messagesFor,
    touchTranscript,
    retainedTranscriptSessionIds,
    invalidatePartFetches,
    forgetTranscript,
    trimInactiveTranscripts,
    clearTranscriptCaches,
    pinPartDetail,
    invalidatePartDetails,
    fetchPartDetail,
    fetchParts,
    refreshPartsAfterIdle,
    fetchTodos,
    isDiscardedMessage,
    timeline,
  }
}
