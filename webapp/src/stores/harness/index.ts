/**
 * Harness Pinia store.
 *
 * Owns the harness block model (`HarnessSession` + `HarnessMessage` with
 * `parts[]` + todos + pending permission requests). All streaming
 * transitions delegate to the pure reducers in `@opencuria/chat-core/harnessReducer`.
 */

import { defineStore } from 'pinia'

import { createComposer } from './composer'
import { createQueues } from './queues'
import { createRealtime } from './realtime'
import { createSessions } from './sessions'
import {
  createHarnessGetters,
  createHarnessState,
  type HarnessActions,
  type HarnessState,
} from './state'
import { createTranscripts } from './transcripts'
import { createWithdrawals } from './withdrawals'

/**
 * The cross-module actions, forwarded to the composed actions once they exist:
 * the action modules call each other through it.
 */
function forwardActions(resolve: () => HarnessActions): HarnessActions {
  return {
    get timeline() {
      return resolve().timeline
    },
    messagesFor: (sessionId) => resolve().messagesFor(sessionId),
    touchTranscript: (...args) => {
      resolve().touchTranscript(...args)
    },
    trimInactiveTranscripts: () => {
      resolve().trimInactiveTranscripts()
    },
    forgetTranscript: (sessionId) => {
      resolve().forgetTranscript(sessionId)
    },
    clearTranscriptCaches: () => {
      resolve().clearTranscriptCaches()
    },
    invalidatePartDetails: (...args) => {
      resolve().invalidatePartDetails(...args)
    },
    isDiscardedMessage: (...args) => resolve().isDiscardedMessage(...args),
    fetchParts: (...args) => resolve().fetchParts(...args),
    setQueuedSteers: (...args) => {
      resolve().setQueuedSteers(...args)
    },
    setScheduledMessages: (...args) => {
      resolve().setScheduledMessages(...args)
    },
    beginWithdrawal: (...args) => resolve().beginWithdrawal(...args),
    beginStop: (...args) => resolve().beginStop(...args),
    watchStop: (...args) => resolve().watchStop(...args),
    settleLoadedChat: (sessionId) => {
      resolve().settleLoadedChat(sessionId)
    },
    settleQueues: (sessionId) => {
      resolve().settleQueues(sessionId)
    },
    settleWithdrawn: (sessionId) => {
      resolve().settleWithdrawn(sessionId)
    },
    abandonWithdrawals: () => {
      resolve().abandonWithdrawals()
    },
    sessionTransitioning: (sessionId) => resolve().sessionTransitioning(sessionId),
    handsBack: (sessionId, written) => resolve().handsBack(sessionId, written),
    setActiveSession: (sessionId) => {
      resolve().setActiveSession(sessionId)
    },
    markSessionRead: (...args) => resolve().markSessionRead(...args),
    markViewedSessionRead: () => {
      resolve().markViewedSessionRead()
    },
    trackUserTurn: (sessionId, request) => resolve().trackUserTurn(sessionId, request),
    upsertSession: (session) => resolve().upsertSession(session),
    noteChange: (...args) => {
      resolve().noteChange(...args)
    },
    changeSession: (...args) => {
      resolve().changeSession(...args)
    },
    postTurn: (...args) => resolve().postTurn(...args),
    stopRun: (sessionId) => resolve().stopRun(sessionId),
    handlePermissionResolved: (...args) => {
      resolve().handlePermissionResolved(...args)
    },
  }
}

function createActions(state: HarnessState) {
  const harness = forwardActions(() => actions)
  const actions = {
    ...createTranscripts(state, harness),
    ...createWithdrawals(state, harness),
    ...createQueues(state, harness),
    ...createSessions(state, harness),
    ...createRealtime(state, harness),
  } satisfies HarnessActions
  return actions
}

type Actions = ReturnType<typeof createActions>

/** The state the store exposes; revisions, flights and counters stay internal. */
function publicState(state: HarnessState) {
  return {
    sessions: state.sessions,
    messagesBySession: state.messagesBySession,
    todosBySession: state.todosBySession,
    pendingPermissions: state.pendingPermissions,
    pendingQuestions: state.pendingQuestions,
    queuedSteers: state.queuedSteers,
    scheduledMessages: state.scheduledMessages,
    stoppingSessionIds: state.stoppingSessionIds,
    activeSessionId: state.activeSessionId,
    viewingSessionId: state.viewingSessionId,
    composerChat: state.composerChat,
    loading: state.loading,
    sessionsLoaded: state.sessionsLoaded,
    sessionsLoadedWorkspace: state.sessionsLoadedWorkspace,
    error: state.error,
    modelInput: state.modelInput,
    effortInput: state.effortInput,
    agentConfigs: state.agentConfigs,
    composerDirty: state.composerDirty,
    dismissedNoticeIds: state.dismissedNoticeIds,
    loadErrors: state.loadErrors,
  }
}

/** The actions the store exposes; the cross-module helpers stay internal. */
function publicActions(actions: Actions) {
  return {
    fetchSessions: actions.fetchSessions,
    setActiveSession: actions.setActiveSession,
    setViewingSession: actions.setViewingSession,
    markViewedSessionRead: actions.markViewedSessionRead,
    markSessionRead: actions.markSessionRead,
    fetchParts: actions.fetchParts,
    loadOlderMessages: actions.loadOlderMessages,
    fetchPartDetail: actions.fetchPartDetail,
    pinPartDetail: actions.pinPartDetail,
    refreshPartsAfterIdle: actions.refreshPartsAfterIdle,
    fetchTodos: actions.fetchTodos,
    createSession: actions.createSession,
    sendMessage: actions.sendMessage,
    steerSession: actions.steerSession,
    withdrawSteer: actions.withdrawSteer,
    scheduleMessage: actions.scheduleMessage,
    rescheduleMessage: actions.rescheduleMessage,
    withdrawScheduledMessage: actions.withdrawScheduledMessage,
    sendScheduledMessageNow: actions.sendScheduledMessageNow,
    ensureUserTurnLoaded: actions.ensureUserTurnLoaded,
    forkSession: actions.forkSession,
    editMessage: actions.editMessage,
    renameSession: actions.renameSession,
    removeSession: actions.removeSession,
    updateSessionMode: actions.updateSessionMode,
    abortSession: actions.abortSession,
    dismissNotice: actions.dismissNotice,
    resolvePermission: actions.resolvePermission,
    resolveQuestion: actions.resolveQuestion,
    // Real-time
    messagesFor: actions.messagesFor,
    handlePartUpdated: actions.handlePartUpdated,
    handleTodoUpdated: actions.handleTodoUpdated,
    handleSessionSummary: actions.handleSessionSummary,
    handleSteerQueue: actions.handleSteerQueue,
    handleScheduledMessages: actions.handleScheduledMessages,
    handleSubtaskStarted: actions.handleSubtaskStarted,
    handleSubtaskFinished: actions.handleSubtaskFinished,
    handleSessionStatus: actions.handleSessionStatus,
    handlePermissionRequired: actions.handlePermissionRequired,
    handlePermissionResolved: actions.handlePermissionResolved,
    handleQuestionRequired: actions.handleQuestionRequired,
    handleQuestionResolved: actions.handleQuestionResolved,
  }
}

/** Forget every session, transcript and selection (sign-out, organization switch). */
function resetHarness(state: HarnessState, actions: Actions): void {
  actions.clearTranscriptCaches()
  state.sessions.value = []
  state.counters.activeSelection += 1
  state.counters.sessions += 1
  state.counters.sessionsWorkspace = null
  state.sessionFetches.clear()
  actions.setActiveSession(null)
  state.viewingSessionId.value = null
  state.loading.value = false
  state.sessionsLoaded.value = false
  state.sessionsLoadedWorkspace.value = null
  state.error.value = null
  state.agentConfigs.value = []
  state.composerDirty.value = false
}

export const useHarnessStore = defineStore('harness', () => {
  const state = createHarnessState()
  const actions = createActions(state)
  return {
    ...publicState(state),
    ...createHarnessGetters(state),
    ...publicActions(actions),
    ...createComposer(state),
    reset: () => {
      resetHarness(state, actions)
    },
  }
})
