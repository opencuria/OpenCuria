import { defineStore } from 'pinia'
import { computed } from 'vue'
import type { MonacoChangeRange } from '@/lib/monacoChanges'
import { applyChange, saveTab, updateContent } from './edits'
import { refreshWorkspaceFiles, reloadTab } from './loads'
import { isDirty, projectTab } from './model'
import { createEditorState, documentFor } from './state'
import {
  activateTab,
  closeTab,
  openCommitDiff,
  openDiff,
  openFile,
  reset,
  setMarkdownPreview,
  setWorkspace,
  showChat,
  type CommitDiffTarget,
  type WorktreeDiffTarget,
} from './tabs'

/** Buffers belong to documents, so file and working-tree diff tabs share edits. */
export const useEditorStore = defineStore('editor', () => {
  const state = createEditorState()
  const { workspaceId, pendingCloseId } = state

  const tabs = computed(() =>
    state.allTabs.value
      .filter((tab) => tab.workspaceId === workspaceId.value)
      .map((tab) => projectTab(tab, documentFor(state, tab))),
  )
  const activeTab = computed(() => {
    const id = workspaceId.value ? state.activeIds.value[workspaceId.value] : null
    return tabs.value.find((tab) => tab.id === id) ?? null
  })
  const isOpen = computed(
    () => !!workspaceId.value && !!state.visible.value[workspaceId.value] && !!activeTab.value,
  )
  const hasUnsavedChanges = computed(() => [...state.documents.value.values()].some(isDirty))

  return {
    workspaceId,
    tabs,
    activeTab,
    isOpen,
    hasUnsavedChanges,
    pendingCloseId,
    setWorkspace: (id: string | null) => {
      setWorkspace(state, id)
    },
    activateTab: (id: string) => {
      activateTab(state, id)
    },
    showChat: () => {
      showChat(state)
    },
    setMarkdownPreview: (id: string, preview: boolean) => {
      setMarkdownPreview(state, id, preview)
    },
    openFile: (wsId: string, path: string) => openFile(state, wsId, path),
    openDiff: (target: WorktreeDiffTarget) => openDiff(state, target),
    openCommitDiff: (target: CommitDiffTarget) => openCommitDiff(state, target),
    updateContent: (id: string, content: string) => {
      updateContent(state, id, content)
    },
    saveTab: (id: string) => saveTab(state, id),
    reloadTab: (id: string, discardChanges = false) => reloadTab(state, id, discardChanges),
    closeTab: (id: string, force = false) => closeTab(state, id, force),
    refreshWorkspaceFiles: (wsId: string, paths?: string[]) =>
      refreshWorkspaceFiles(state, wsId, paths),
    applyChange: (id: string, action: 'stage' | 'revert', range: MonacoChangeRange) =>
      applyChange(state, id, action, range),
    reset: () => {
      reset(state)
    },
  }
})
