/** Loading documents and diff tabs: one load per document or tab at a time, abortable. */
import type { RawGitFileContent } from '@opencuria/chat-core/gitTypes'
import { applyDocumentRead, readDocument } from './documents'
import { diffSource, readDiff, type DiffSource } from './diffs'
import {
  fileErrorMessage,
  isDirty,
  utf8Size,
  worktreePath,
  type EditorDocument,
  type EditorTabState,
} from './model'
import { documentFor, stateFor, type EditorState } from './state'

async function runDocumentLoad(
  state: EditorState,
  key: string,
  document: EditorDocument,
  controller: AbortController,
): Promise<boolean> {
  try {
    const read = await readDocument(document, controller.signal)
    if (controller.signal.aborted || state.documents.value.get(key) !== document) return false
    applyDocumentRead(document, read)
    document.loaded = true
    document.conflict = false
    return true
  } catch (error) {
    if (!controller.signal.aborted) document.error = fileErrorMessage(error)
    return false
  } finally {
    if (state.documentControllers.get(key) === controller) {
      document.loading = false
      state.documentControllers.delete(key)
      state.documentLoads.delete(key)
    }
  }
}

/** Loads a document unless it has unsaved edits (kept unless `discardChanges`). */
export function loadDocument(
  state: EditorState,
  key: string,
  discardChanges = false,
): Promise<boolean> {
  const document = state.documents.value.get(key)
  if (!document) return Promise.resolve(false)
  const pending = state.documentLoads.get(key)
  if (pending) return pending
  if (isDirty(document) && !discardChanges) return Promise.resolve(false)
  const controller = new AbortController()
  state.documentControllers.set(key, controller)
  document.loading = true
  document.error = null
  const run = runDocumentLoad(state, key, document, controller)
  state.documentLoads.set(key, run)
  return run
}

/** An idle, clean, writable buffer. */
function followsWorktree(document: EditorDocument): boolean {
  return !isDirty(document) && !document.loading && !document.saving && !document.readOnly
}

/** A clean shared buffer follows the exact worktree snapshot a diff read. */
function followWorktree(document: EditorDocument | undefined, worktree: RawGitFileContent): void {
  if (!document || !followsWorktree(document)) return
  const size = utf8Size(worktree.content)
  Object.assign(document, {
    content: worktree.content,
    savedContent: worktree.content,
    revision: worktree.revision,
    loaded: true,
    error: null,
    conflict: false,
    size,
    previewBytes: size,
  } satisfies Partial<EditorDocument>)
}

async function runDiffLoad(
  state: EditorState,
  tab: EditorTabState,
  source: DiffSource,
  controller: AbortController,
): Promise<boolean> {
  try {
    const read = await readDiff(source, controller.signal)
    if (controller.signal.aborted || stateFor(state, tab.id) !== tab) return false
    tab.originalContent = read.original
    tab.content = read.modified
    if (read.kind === 'worktree') {
      tab.indexRevision = read.indexRevision
      tab.worktreeRevision = read.worktreeRevision
      tab.headRevision = read.headRevision
      followWorktree(documentFor(state, tab), read.worktree)
    }
    tab.loaded = true
    tab.conflict = false
    return true
  } catch (error) {
    if (!controller.signal.aborted) tab.error = fileErrorMessage(error)
    return false
  } finally {
    if (state.tabControllers.get(tab.id) === controller) {
      tab.loading = false
      state.tabControllers.delete(tab.id)
      state.tabLoads.delete(tab.id)
    }
  }
}

export function loadDiff(state: EditorState, tab: EditorTabState): Promise<boolean> {
  const pending = state.tabLoads.get(tab.id)
  if (pending) return pending
  const source = diffSource(tab)
  if (!source) return Promise.resolve(false)
  const controller = new AbortController()
  state.tabControllers.set(tab.id, controller)
  tab.loading = true
  tab.error = null
  const run = runDiffLoad(state, tab, source, controller)
  state.tabLoads.set(tab.id, run)
  return run
}

/** Reloads a tab's buffer (kept while saving or edited, unless `discardChanges`). */
function reloadBuffer(state: EditorState, key: string, discardChanges: boolean): Promise<boolean> {
  const document = state.documents.value.get(key)
  if (!document) return Promise.resolve(true)
  if (document.saving || (isDirty(document) && !discardChanges)) return Promise.resolve(false)
  return loadDocument(state, key, discardChanges)
}

export async function reloadTab(
  state: EditorState,
  id: string,
  discardChanges = false,
): Promise<boolean> {
  const tab = stateFor(state, id)
  if (!tab || tab.busy) return false
  if (tab.documentKey && !(await reloadBuffer(state, tab.documentKey, discardChanges))) return false
  if (tab.kind === 'file') return true
  return loadDiff(state, tab)
}

/** Refresh clean buffers only; unsaved documents survive workspace file events. */
export async function refreshWorkspaceFiles(
  state: EditorState,
  workspaceId: string,
  paths?: string[],
): Promise<void> {
  const affected = (path: string | null): boolean =>
    !paths || (path !== null && paths.includes(path))
  const clean = [...state.documents.value.entries()].filter(
    ([, document]) =>
      document.workspaceId === workspaceId &&
      affected(document.path) &&
      !isDirty(document) &&
      !document.saving,
  )
  await Promise.all(clean.map(([key]) => loadDocument(state, key)))
  const diffs = state.allTabs.value.filter(
    (tab) => tab.workspaceId === workspaceId && tab.kind === 'diff' && affected(worktreePath(tab)),
  )
  await Promise.all(diffs.map((tab) => loadDiff(state, tab)))
}
