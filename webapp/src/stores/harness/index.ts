/**
 * Harness Pinia store.
 *
 * Owns the harness block model (`HarnessSession` + `HarnessMessage` with
 * `parts[]` + todos + pending permission requests). All streaming
 * transitions delegate to the pure reducers in `@opencuria/chat-core/harnessReducer`.
 */

import { defineStore } from 'pinia'

import type { HarnessSessionMode } from '@opencuria/chat-core/harness'
import {
  resolveCatalogModel,
  snapEffort,
  type ProviderModel,
} from '@opencuria/chat-core/harnessModels'
import { loadAgentConfigsCached } from '@/services/agentConfigs'
import { createQueues } from './queues'
import { createRealtime } from './realtime'
import { createSessions } from './sessions'
import { createHarnessGetters, createHarnessState, type HarnessActions } from './state'
import { createTranscripts } from './transcripts'

export const useHarnessStore = defineStore('harness', () => {
  const state = createHarnessState()
  const getters = createHarnessGetters(state)
  const harness = {} as HarnessActions
  const actions = {
    ...createTranscripts(state, harness),
    ...createQueues(state, harness),
    ...createSessions(state, harness),
    ...createRealtime(state, harness),
  }
  Object.assign(harness, actions satisfies HarnessActions)
  const {
    sessions,
    activeSessionId,
    viewingSessionId,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    modelInput,
    effortInput,
    agentConfigs,
    composerDirty,
    sessionFetches,
    counters,
  } = state

  // Load agent configs (cached); failures yield [].
  async function loadAgentConfigs(): Promise<void> {
    try {
      agentConfigs.value = await loadAgentConfigsCached()
    } catch {
      agentConfigs.value = []
    }
  }

  // Agent default {model, effort} for a mode.
  function agentDefault(mode: HarnessSessionMode): { model: string; effort: string } {
    const found =
      agentConfigs.value.find((item) => item.agent === mode && item.mode === 'primary') ??
      agentConfigs.value.find((item) => item.agent === mode)
    return { model: found?.model ?? '', effort: found?.effort ?? '' }
  }

  // Apply mode defaults unless the user customized the composer.
  function ensureComposerDefaults(mode: HarnessSessionMode, catalog: ProviderModel[] = []): void {
    if (composerDirty.value) return
    const defaults = agentDefault(mode)
    modelInput.value = defaults.model
    const catalogModel = resolveCatalogModel(catalog, defaults.model)
    effortInput.value = catalogModel ? snapEffort(catalogModel, defaults.effort) : defaults.effort
  }

  // Manual model change.
  function setComposerModel(v: string): void {
    modelInput.value = v
    composerDirty.value = true
  }

  // Manual effort change.
  function setComposerEffort(v: string): void {
    effortInput.value = v
    composerDirty.value = true
  }

  // Mark dirty without changing values (child-driven updates).
  function markComposerDirty(): void {
    composerDirty.value = true
  }

  // Load session values into the composer; resets dirty.
  function loadSessionIntoComposer(model: string, effort: string): void {
    modelInput.value = model
    effortInput.value = effort
    composerDirty.value = false
  }

  // Force-apply mode defaults (clears dirty first).
  function resetComposer(mode: HarnessSessionMode, catalog: ProviderModel[] = []): void {
    composerDirty.value = false
    ensureComposerDefaults(mode, catalog)
  }

  function reset(): void {
    actions.clearTranscriptCaches()
    sessions.value = []
    counters.activeSelection += 1
    counters.sessions += 1
    counters.sessionsWorkspace = null
    sessionFetches.clear()
    actions.setActiveSession(null)
    viewingSessionId.value = null
    loading.value = false
    sessionsLoaded.value = false
    sessionsLoadedWorkspace.value = null
    error.value = null
    agentConfigs.value = []
    composerDirty.value = false
  }

  return {
    // State
    sessions,
    messagesBySession: state.messagesBySession,
    todosBySession: state.todosBySession,
    pendingPermissions: state.pendingPermissions,
    pendingQuestions: state.pendingQuestions,
    queuedSteers: state.queuedSteers,
    scheduledMessages: state.scheduledMessages,
    pendingPrompts: state.pendingPrompts,
    stoppingSessionIds: state.stoppingSessionIds,
    activeSessionId,
    viewingSessionId,
    loading,
    sessionsLoaded,
    sessionsLoadedWorkspace,
    error,
    modelInput,
    effortInput,
    agentConfigs,
    composerDirty,
    dismissedNoticeIds: state.dismissedNoticeIds,
    // Getters
    activeSession: getters.activeSession,
    activeMessages: getters.activeMessages,
    activeTodos: getters.activeTodos,
    activeQueuedSteers: getters.activeQueuedSteers,
    activeScheduledMessages: getters.activeScheduledMessages,
    activePermissionRequests: getters.activePermissionRequests,
    activeQuestionRequests: getters.activeQuestionRequests,
    activeSessionLineage: getters.activeSessionLineage,
    // Actions
    fetchSessions: actions.fetchSessions,
    setActiveSession: actions.setActiveSession,
    setViewingSession: actions.setViewingSession,
    markViewedSessionRead: actions.markViewedSessionRead,
    markSessionRead: actions.markSessionRead,
    fetchParts: actions.fetchParts,
    fetchPartDetail: actions.fetchPartDetail,
    pinPartDetail: actions.pinPartDetail,
    detailErrors: state.detailErrors,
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
    loadAgentConfigs,
    agentDefault,
    ensureComposerDefaults,
    setComposerModel,
    setComposerEffort,
    markComposerDirty,
    loadSessionIntoComposer,
    resetComposer,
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
    reset,
  }
})
