/** Editing buffers: typing, saving, and staging or reverting single diff changes. */
import type { GitOperationRequest } from '@opencuria/chat-core/gitTypes'
import { saveEditorFile } from '@/services/editor.api'
import { runGitOperation } from '@/services/git.api'
import { buildMonacoChangePatch, type MonacoChangeRange } from '@/lib/monacoChanges'
import { refreshWorkspaceFiles } from './loads'
import {
  fileErrorMessage,
  isDirty,
  isStaleDocument,
  utf8Size,
  worktreePath,
  type EditorDocument,
  type EditorTabState,
} from './model'
import { documentFor, stateFor, type EditorState } from './state'

/** One save: the content and revision the request sends. */
interface SaveRequest {
  key: string
  document: EditorDocument
  content: string
  revision: string
}

type ChangeAction = 'stage' | 'revert'
type PatchOperation = 'stage' | 'discard' | 'unstage'
type RevisionGuards = Pick<
  GitOperationRequest,
  'expected_index_revision' | 'expected_worktree_revision' | 'expected_head_revision' | 'old_path'
>

export function updateContent(state: EditorState, id: string, content: string): void {
  const tab = stateFor(state, id)
  const document = tab ? documentFor(state, tab) : undefined
  if (!document?.loaded || document.loading || document.readOnly) return
  document.content = content
}

function editable(document: EditorDocument): boolean {
  return !document.readOnly && document.loaded && !document.loading
}

/** File and diff tabs showing the saved file take its new worktree revision. */
function showsSavedFile(tab: EditorTabState, key: string, document: EditorDocument): boolean {
  if (tab.workspaceId !== document.workspaceId) return false
  return tab.documentKey === key || worktreePath(tab) === document.path
}

function applySaved(
  state: EditorState,
  request: SaveRequest,
  content: string,
  revision: string,
): void {
  const { key, document } = request
  document.savedContent = content
  document.revision = revision
  document.conflict = false
  document.size = utf8Size(content)
  for (const sibling of state.allTabs.value) {
    if (!showsSavedFile(sibling, key, document)) continue
    sibling.worktreeRevision = revision
    sibling.error = null
    sibling.conflict = false
  }
}

async function runSave(state: EditorState, request: SaveRequest): Promise<boolean> {
  const { key, document } = request
  document.saving = true
  document.error = null
  try {
    const result = await saveEditorFile(
      document.workspaceId,
      document.path,
      request.content,
      request.revision,
    )
    if (state.documents.value.get(key) !== document) return false
    applySaved(state, request, result.content, result.revision)
    // Keep edits made while this save was in flight.
    return !isDirty(document)
  } catch (error) {
    document.conflict = isStaleDocument(error)
    document.error = document.conflict
      ? 'The file changed on disk. Reload it before saving to avoid overwriting those changes.'
      : fileErrorMessage(error)
    return false
  } finally {
    if (state.documents.value.get(key) === document) {
      document.saving = false
      state.documentSaves.delete(key)
    }
  }
}

export function saveTab(state: EditorState, id: string): Promise<boolean> {
  const key = stateFor(state, id)?.documentKey
  const document = key ? state.documents.value.get(key) : undefined
  if (!key || !document?.revision || !editable(document)) return Promise.resolve(false)
  if (!isDirty(document)) return Promise.resolve(true)
  const pending = state.documentSaves.get(key)
  if (pending) return pending
  const { content, revision } = document
  const run = runSave(state, { key, document, content, revision })
  state.documentSaves.set(key, run)
  return run
}

function patchOperation(tab: EditorTabState, action: ChangeAction): PatchOperation | null {
  if (tab.staged) return action === 'revert' ? null : 'unstage'
  return action === 'revert' ? 'discard' : 'stage'
}

/** Compare-and-swap guards of the revisions the diff showed. */
function revisionGuards(tab: EditorTabState): RevisionGuards | null {
  if (!tab.indexRevision || !tab.worktreeRevision) return null
  const guards = {
    expected_index_revision: tab.indexRevision,
    expected_worktree_revision: tab.worktreeRevision,
  }
  if (!tab.staged) return guards
  if (!tab.headRevision) return null
  return { ...guards, expected_head_revision: tab.headRevision, old_path: tab.oldPath }
}

function patchRequest(
  tab: EditorTabState,
  content: string,
  action: ChangeAction,
  range: MonacoChangeRange,
): GitOperationRequest | null {
  const operation = patchOperation(tab, action)
  const guards = revisionGuards(tab)
  if (!operation || !guards || !tab.repoPath) return null
  const patch = buildMonacoChangePatch(tab.originalContent, content, range, operation)
  if (!patch) return null
  return {
    operation: `${operation}_patch`,
    repo_path: tab.repoPath,
    path: tab.path,
    patch,
    ...guards,
  }
}

async function runPatch(
  state: EditorState,
  tab: EditorTabState,
  request: GitOperationRequest,
): Promise<boolean> {
  tab.busy = true
  tab.error = null
  try {
    await runGitOperation(tab.workspaceId, request)
    await refreshWorkspaceFiles(state, tab.workspaceId)
    return true
  } catch (error) {
    tab.conflict = isStaleDocument(error)
    tab.error = tab.conflict
      ? 'The file or Git state changed. Reload the diff before trying again.'
      : fileErrorMessage(error)
    return false
  } finally {
    tab.busy = false
  }
}

function idleDiffTab(state: EditorState, id: string): EditorTabState | null {
  const tab = stateFor(state, id)
  if (tab?.kind !== 'diff' || !tab.loaded || tab.loading || tab.busy || !tab.repoPath) return null
  return tab
}

/** Stages, unstages or reverts one change of a loaded working-tree diff. */
export async function applyChange(
  state: EditorState,
  id: string,
  action: ChangeAction,
  range: MonacoChangeRange,
): Promise<boolean> {
  const tab = idleDiffTab(state, id)
  if (!tab) return false
  const document = documentFor(state, tab)
  if (document && (isDirty(document) || document.saving)) {
    tab.error = 'Save the file before staging or reverting changes.'
    return false
  }
  const request = patchRequest(tab, document?.content ?? tab.content, action, range)
  if (!request) return false
  return runPatch(state, tab, request)
}
