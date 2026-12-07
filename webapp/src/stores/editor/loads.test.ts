import { beforeEach, describe, expect, it, vi } from 'vitest'

import { readEditorFile } from '@/services/editor.api'
import { readGitFileContent } from '@/services/git.api'
import { loadDiff, loadDocument, refreshWorkspaceFiles, reloadTab } from './loads'
import { createTabState, documentKey, emptyDocument, type EditorTabState } from './model'
import { createEditorState, type EditorState } from './state'

vi.mock('@/services/editor.api', () => ({ readEditorFile: vi.fn() }))
vi.mock('@/services/git.api', () => ({ readGitFileContent: vi.fn() }))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

const KEY = documentKey('ws', '/r/a.ts')

/** A state with the document of `/r/a.ts` (clean unless `content` is set). */
function stateWithDocument(content?: string): EditorState {
  const state = createEditorState()
  state.documents.value.set(KEY, {
    ...emptyDocument('ws', '/r/a.ts'),
    loaded: true,
    savedContent: 'saved',
    content: content ?? 'saved',
  })
  return state
}

function document(state: EditorState) {
  const found = state.documents.value.get(KEY)
  if (!found) throw new Error('no document')
  return found
}

/** An unstaged diff tab of `a.ts` in repository `/r` that shares the document. */
function addDiffTab(state: EditorState): EditorTabState {
  state.allTabs.value.push(
    createTabState(
      { id: 'diff', workspaceId: 'ws', kind: 'diff', path: 'a.ts', repoPath: '/r' },
      KEY,
    ),
  )
  const tab = state.allTabs.value[state.allTabs.value.length - 1]
  if (!tab) throw new Error('no tab')
  return tab
}

beforeEach(() => {
  vi.mocked(readEditorFile).mockReset()
  vi.mocked(readEditorFile).mockResolvedValue({ path: '/r/a.ts', content: 'disk', revision: 'r2' })
  vi.mocked(readGitFileContent).mockReset()
  vi.mocked(readGitFileContent).mockImplementation((_ws, file) =>
    Promise.resolve({
      ok: true,
      content: `${file.revision} text`,
      revision: file.revision,
      exists: true,
    }),
  )
})

describe('loadDocument', () => {
  it('loads a clean document once even when asked twice', async () => {
    const state = stateWithDocument()
    const first = loadDocument(state, KEY)
    expect(loadDocument(state, KEY)).toBe(first)
    expect(document(state).loading).toBe(true)
    await expect(first).resolves.toBe(true)
    expect(readEditorFile).toHaveBeenCalledTimes(1)
    expect(document(state)).toMatchObject({ content: 'disk', revision: 'r2', loading: false })
    expect(state.documentLoads.size).toBe(0)
  })

  it('keeps unsaved edits unless they are discarded', async () => {
    const state = stateWithDocument('edited')
    await expect(loadDocument(state, KEY)).resolves.toBe(false)
    expect(document(state).content).toBe('edited')
    await expect(loadDocument(state, KEY, true)).resolves.toBe(true)
    expect(document(state).content).toBe('disk')
    await expect(loadDocument(state, 'missing')).resolves.toBe(false)
  })

  it('records a failed load and ignores a document replaced meanwhile', async () => {
    const state = stateWithDocument()
    vi.mocked(readEditorFile).mockRejectedValueOnce(new Error('Permission denied'))
    await expect(loadDocument(state, KEY)).resolves.toBe(false)
    expect(document(state)).toMatchObject({ error: 'Permission denied', loading: false })

    const pending = loadDocument(state, KEY)
    state.documents.value.set(KEY, emptyDocument('ws', '/r/a.ts'))
    await expect(pending).resolves.toBe(false)
    expect(document(state).content).toBe('')
  })
})

describe('loadDiff', () => {
  it('reads both sides and lets a clean shared buffer follow the worktree', async () => {
    const state = stateWithDocument()
    const tab = addDiffTab(state)
    await expect(loadDiff(state, tab)).resolves.toBe(true)
    expect(state.allTabs.value[0]).toMatchObject({
      originalContent: 'index text',
      content: 'worktree text',
      indexRevision: 'index',
      worktreeRevision: 'worktree',
      loaded: true,
      loading: false,
    })
    expect(document(state)).toMatchObject({ content: 'worktree text', revision: 'worktree' })
  })

  it('leaves an edited buffer alone and reports unreadable sides', async () => {
    const state = stateWithDocument('edited')
    const tab = addDiffTab(state)
    await loadDiff(state, tab)
    expect(document(state).content).toBe('edited')
    vi.mocked(readGitFileContent).mockRejectedValueOnce(new Error('Not a repository'))
    await expect(loadDiff(state, tab)).resolves.toBe(false)
    expect(state.allTabs.value[0]?.error).toBe('Not a repository')
    const plain = createTabState({ id: 'p', workspaceId: 'ws', kind: 'diff', path: 'a' }, null)
    await expect(loadDiff(state, plain)).resolves.toBe(false)
  })
})

describe('reloadTab and refreshWorkspaceFiles', () => {
  it('reloads a file tab through its buffer, never while busy or saving', async () => {
    const state = stateWithDocument()
    state.allTabs.value.push(
      createTabState({ id: 'f', workspaceId: 'ws', kind: 'file', path: '/r/a.ts' }, KEY),
    )
    await expect(reloadTab(state, 'f')).resolves.toBe(true)
    expect(readEditorFile).toHaveBeenCalledTimes(1)
    document(state).saving = true
    await expect(reloadTab(state, 'f')).resolves.toBe(false)
    const [tab] = state.allTabs.value
    if (tab) tab.busy = true
    await expect(reloadTab(state, 'f')).resolves.toBe(false)
    await expect(reloadTab(state, 'unknown')).resolves.toBe(false)
    expect(readEditorFile).toHaveBeenCalledTimes(1)
  })

  it('refreshes only clean buffers and diffs of the changed paths', async () => {
    const state = stateWithDocument()
    const otherKey = documentKey('ws', '/r/b.ts')
    state.documents.value.set(otherKey, { ...emptyDocument('ws', '/r/b.ts'), content: 'dirty' })
    addDiffTab(state)
    await refreshWorkspaceFiles(state, 'ws', ['/r/a.ts', '/r/b.ts'])
    expect(vi.mocked(readEditorFile).mock.calls.map((call) => call[1])).toEqual(['/r/a.ts'])
    expect(readGitFileContent).toHaveBeenCalled()

    vi.mocked(readEditorFile).mockClear()
    vi.mocked(readGitFileContent).mockClear()
    await refreshWorkspaceFiles(state, 'ws', ['/r/other.ts'])
    await refreshWorkspaceFiles(state, 'other-ws')
    expect(readEditorFile).not.toHaveBeenCalled()
    expect(readGitFileContent).not.toHaveBeenCalled()
  })
})
