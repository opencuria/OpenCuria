/**
 * Workspace Pinia store.
 *
 * Manages workspace lifecycle state. Agent conversations live in the
 * harness store (`stores/harness`) as HarnessSessions.
 */

import { defineStore } from 'pinia'

import { createActions } from './actions'
import { createWorkspaceState } from './state'
import { createSync } from './sync'
import { createTransitions } from './transitions'

export const useWorkspaceStore = defineStore('workspaces', () => {
  const state = createWorkspaceState()
  const transitions = createTransitions(state)
  const sync = createSync(state, transitions)
  const actions = createActions(state, transitions, sync.fetchWorkspaces)

  return {
    // State
    workspaces: state.workspaces,
    activeWorkspace: state.activeWorkspace,
    loading: state.loading,
    loaded: state.loaded,
    error: state.error,
    pendingWorkspaceOperations: state.pendingWorkspaceOperations,
    pendingCaptures: state.pendingCaptures,
    // Actions
    fetchWorkspaces: sync.fetchWorkspaces,
    fetchWorkspaceDetail: sync.fetchWorkspaceDetail,
    createWorkspace: actions.createWorkspace,
    updateWorkspace: actions.updateWorkspace,
    renameWorkspace: actions.renameWorkspace,
    stopWorkspace: actions.stopWorkspace,
    resumeWorkspace: actions.resumeWorkspace,
    removeWorkspace: actions.removeWorkspace,
    recreateWorkspace: actions.recreateWorkspace,
    // Image instance actions
    createImageInstance: actions.createImageInstance,
    // Lifecycle fences
    isWorkspaceTransitioning: transitions.isWorkspaceTransitioning,
    canUseWorkspace: transitions.canUseWorkspace,
    workspaceRuns: transitions.workspaceRuns,
    captureImage: transitions.captureImage,
    getWorkspaceTransitionLabel: transitions.getWorkspaceTransitionLabel,
    // Real-time
    updateWorkspaceStatus: sync.updateWorkspaceStatus,
    updateWorkspaceOperation: sync.updateWorkspaceOperation,
    handleStatusChanged: sync.handleStatusChanged,
    handleOperationChanged: sync.handleOperationChanged,
    updateWorkspaceRunnerOnline: sync.updateWorkspaceRunnerOnline,
    updateWorkspaceDiskUsage: sync.updateWorkspaceDiskUsage,
    handleWorkspaceError: sync.handleWorkspaceError,
  }
})
