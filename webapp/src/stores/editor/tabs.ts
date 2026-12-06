/** Opening, showing and closing editor tabs. */
import { reactive } from 'vue'
import { loadDiff, loadDocument } from './loads'
import {
  bufferPath,
  createTabState,
  documentKey,
  emptyDocument,
  isDirty,
  type EditorTabState,
  type TabSpec,
} from './model'
import {
  documentFor,
  nextGeneration,
  releaseClosedModels,
  stateFor,
  type EditorState,
} from './state'

/** A working-tree diff of one repository file; `oldPath` is its HEAD path when renamed. */
export interface WorktreeDiffTarget {
  workspaceId: string
  repoPath: string
  path: string
  staged?: boolean
  oldPath?: string
}

/** One file of a commit against the commit's first parent. */
export interface CommitDiffTarget {
  workspaceId: string
  repoPath: string
  path: string
  commitHash: string
  oldPath?: string
}

export function setWorkspace(state: EditorState, id: string | null): void {
  if (state.workspaceId.value !== id) state.pendingCloseId.value = null
  state.workspaceId.value = id
}

export function activateTab(state: EditorState, id: string): void {
  const tab = stateFor(state, id)
  if (!tab) return
  state.workspaceId.value = tab.workspaceId
  state.activeIds.value[tab.workspaceId] = id
  state.visible.value[tab.workspaceId] = true
}

export function showChat(state: EditorState): void {
  if (state.workspaceId.value) state.visible.value[state.workspaceId.value] = false
}

export function setMarkdownPreview(state: EditorState, id: string, preview: boolean): void {
  const tab = stateFor(state, id)
  if (tab) tab.markdownPreview = preview
}

/** The key of the shared buffer for a file, created empty on first use. */
function bufferKey(state: EditorState, workspaceId: string, path: string): string {
  const key = documentKey(workspaceId, path)
  if (!state.documents.value.has(key))
    state.documents.value.set(key, emptyDocument(workspaceId, path))
  return key
}

/** The open tab with the spec's id, or a new one. */
function openTab(state: EditorState, spec: TabSpec): EditorTabState {
  const existing = stateFor(state, spec.id)
  if (existing) return existing
  const path = bufferPath(spec)
  const tab = reactive(
    createTabState(spec, path === null ? null : bufferKey(state, spec.workspaceId, path)),
  )
  state.allTabs.value.push(tab)
  return tab
}

export async function openFile(
  state: EditorState,
  workspaceId: string,
  path: string,
): Promise<void> {
  const id = JSON.stringify([state.generation, workspaceId, 'file', path])
  const tab = openTab(state, { id, workspaceId, kind: 'file', path })
  activateTab(state, tab.id)
  const document = documentFor(state, tab)
  if (tab.documentKey && document && !document.loaded) await loadDocument(state, tab.documentKey)
}

export async function openDiff(state: EditorState, target: WorktreeDiffTarget): Promise<void> {
  const { workspaceId, repoPath, path, staged = false, oldPath = path } = target
  const id = JSON.stringify([state.generation, workspaceId, 'diff', repoPath, path, staged])
  const tab = openTab(state, { id, workspaceId, kind: 'diff', path, repoPath, staged, oldPath })
  tab.oldPath = oldPath
  activateTab(state, tab.id)
  await loadDiff(state, tab)
}

export async function openCommitDiff(state: EditorState, target: CommitDiffTarget): Promise<void> {
  const { workspaceId, repoPath, path, commitHash, oldPath = path } = target
  const id = JSON.stringify([state.generation, workspaceId, 'commit', repoPath, path, commitHash])
  const tab = openTab(state, {
    id,
    workspaceId,
    kind: 'commit',
    path,
    repoPath,
    commitHash,
    oldPath,
  })
  activateTab(state, tab.id)
  if (!tab.loaded) await loadDiff(state, tab)
}

/** Drops a buffer no open tab uses any more, aborting its load. */
function dropUnusedBuffer(state: EditorState, key: string | null): void {
  if (!key || state.allTabs.value.some((candidate) => candidate.documentKey === key)) return
  state.documentControllers.get(key)?.abort()
  state.documentControllers.delete(key)
  state.documentLoads.delete(key)
  state.documents.value.delete(key)
}

function neighbourId(siblings: EditorTabState[], index: number): string | null {
  return siblings[index + 1]?.id ?? siblings[index - 1]?.id ?? null
}

function removeTab(state: EditorState, tab: EditorTabState): void {
  const { id, workspaceId } = tab
  const siblings = state.allTabs.value.filter((candidate) => candidate.workspaceId === workspaceId)
  const index = siblings.findIndex((candidate) => candidate.id === id)
  state.allTabs.value = state.allTabs.value.filter((candidate) => candidate.id !== id)
  releaseClosedModels(state, [id])
  state.tabControllers.get(id)?.abort()
  state.tabControllers.delete(id)
  state.tabLoads.delete(id)
  if (state.activeIds.value[workspaceId] === id) {
    state.activeIds.value[workspaceId] = neighbourId(siblings, index)
  }
  if (state.pendingCloseId.value === id) state.pendingCloseId.value = null
  dropUnusedBuffer(state, tab.documentKey)
}

/** Closes a tab; unsaved edits ask first (`pendingCloseId`) unless `force`. */
export function closeTab(state: EditorState, id: string, force = false): boolean {
  const tab = stateFor(state, id)
  const document = tab ? documentFor(state, tab) : undefined
  if (!tab || tab.busy || document?.saving) return false
  if (document && isDirty(document) && !force) {
    state.pendingCloseId.value = id
    return false
  }
  removeTab(state, tab)
  return true
}

export function reset(state: EditorState): void {
  const closedIds = state.allTabs.value.map((tab) => tab.id)
  state.generation = nextGeneration()
  for (const controller of state.documentControllers.values()) controller.abort()
  for (const controller of state.tabControllers.values()) controller.abort()
  state.documentControllers.clear()
  state.documentLoads.clear()
  state.documentSaves.clear()
  state.tabControllers.clear()
  state.tabLoads.clear()
  state.allTabs.value = []
  state.documents.value = new Map()
  state.activeIds.value = {}
  state.visible.value = {}
  state.pendingCloseId.value = null
  state.workspaceId.value = null
  releaseClosedModels(state, closedIds)
}
