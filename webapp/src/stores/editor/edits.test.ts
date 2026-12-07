import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiRequestError } from '@opencuria/client/api'

import { saveEditorFile } from '@/services/editor.api'
import { readGitFileContent, runGitOperation } from '@/services/git.api'
import { applyChange, saveTab, updateContent } from './edits'
import { createTabState, documentKey, emptyDocument, type EditorTabState } from './model'
import { createEditorState, type EditorState } from './state'

vi.mock('@/services/editor.api', () => ({ saveEditorFile: vi.fn(), readEditorFile: vi.fn() }))
vi.mock('@/services/git.api', () => ({ runGitOperation: vi.fn(), readGitFileContent: vi.fn() }))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

const KEY = documentKey('ws', '/r/a.ts')
/** The second line changed: `b` became `B`. */
const RANGE = { originalStart: 2, originalEnd: 3, modifiedStart: 2, modifiedEnd: 3 }

/**
 * A file tab `f` and an unstaged diff tab `d` of `/r/a.ts` sharing one loaded
 * buffer saved as `a\nB\n` (the index holds `a\nb\n`); `content` edits it.
 */
function setup(content = 'a\nB\n'): EditorState {
  const state = createEditorState()
  state.documents.value.set(KEY, {
    ...emptyDocument('ws', '/r/a.ts'),
    content,
    savedContent: 'a\nB\n',
    revision: 'r1',
    loaded: true,
  })
  state.allTabs.value.push(
    createTabState({ id: 'f', workspaceId: 'ws', kind: 'file', path: '/r/a.ts' }, KEY),
    {
      ...createTabState(
        { id: 'd', workspaceId: 'ws', kind: 'diff', path: 'a.ts', repoPath: '/r' },
        KEY,
      ),
      originalContent: 'a\nb\n',
      content: 'a\nB\n',
      indexRevision: 'i1',
      worktreeRevision: 'w1',
      loaded: true,
    },
  )
  return state
}

function documentOf(state: EditorState) {
  const found = state.documents.value.get(KEY)
  if (!found) throw new Error('no document')
  return found
}

function tab(state: EditorState, id: string): EditorTabState {
  const found = state.allTabs.value.find((candidate) => candidate.id === id)
  if (!found) throw new Error(`no tab ${id}`)
  return found
}

beforeEach(() => {
  vi.mocked(saveEditorFile).mockReset()
  vi.mocked(runGitOperation).mockReset()
  vi.mocked(readGitFileContent).mockResolvedValue({
    ok: true,
    content: '',
    revision: 'x',
    exists: true,
  })
})

describe('updateContent', () => {
  it('edits only loaded, idle, writable buffers', () => {
    const state = setup()
    updateContent(state, 'f', 'typed')
    expect(documentOf(state).content).toBe('typed')
    documentOf(state).readOnly = true
    updateContent(state, 'f', 'ignored')
    expect(documentOf(state).content).toBe('typed')
    updateContent(state, 'missing', 'ignored')
  })
})

describe('saveTab', () => {
  it('saves an edited buffer once and moves every tab of the file to the new revision', async () => {
    const state = setup('a\nC\n')
    vi.mocked(saveEditorFile).mockResolvedValue({
      path: '/r/a.ts',
      content: 'a\nC\n',
      revision: 'r2',
    })
    const save = saveTab(state, 'f')
    expect(saveTab(state, 'd')).toBe(save)
    expect(documentOf(state).saving).toBe(true)
    await expect(save).resolves.toBe(true)
    expect(saveEditorFile).toHaveBeenCalledWith('ws', '/r/a.ts', 'a\nC\n', 'r1')
    expect(documentOf(state)).toMatchObject({
      savedContent: 'a\nC\n',
      revision: 'r2',
      saving: false,
    })
    expect(tab(state, 'd').worktreeRevision).toBe('r2')
  })

  it('has nothing to save for clean or unsaveable buffers', async () => {
    const state = setup()
    await expect(saveTab(state, 'f')).resolves.toBe(true)
    documentOf(state).content = 'edited'
    documentOf(state).revision = null
    await expect(saveTab(state, 'f')).resolves.toBe(false)
    expect(saveEditorFile).not.toHaveBeenCalled()
  })

  it('keeps edits typed during the save and reports conflicts', async () => {
    const state = setup('v1')
    vi.mocked(saveEditorFile).mockImplementationOnce(() => {
      documentOf(state).content = 'v2'
      return Promise.resolve({ path: '/r/a.ts', content: 'v1', revision: 'r2' })
    })
    await expect(saveTab(state, 'f')).resolves.toBe(false)
    expect(documentOf(state)).toMatchObject({ content: 'v2', savedContent: 'v1' })

    vi.mocked(saveEditorFile).mockRejectedValueOnce(
      new ApiRequestError(409, 'Stale', 'stale_document'),
    )
    await expect(saveTab(state, 'f')).resolves.toBe(false)
    expect(documentOf(state).conflict).toBe(true)
    expect(documentOf(state).error).toMatch(/changed on disk/)
    vi.mocked(saveEditorFile).mockRejectedValueOnce(new Error('Disk full'))
    await saveTab(state, 'f')
    expect(documentOf(state)).toMatchObject({ conflict: false, error: 'Disk full', saving: false })
  })
})

describe('applyChange', () => {
  it('stages one change with the revisions the diff showed', async () => {
    const state = setup()
    vi.mocked(runGitOperation).mockResolvedValue({
      ok: true,
      snapshot: { id: '', name: '', path: '/r', has_more: false },
    })
    await expect(applyChange(state, 'd', 'stage', RANGE)).resolves.toBe(true)
    expect(runGitOperation).toHaveBeenCalledWith(
      'ws',
      expect.objectContaining({
        operation: 'stage_patch',
        repo_path: '/r',
        path: 'a.ts',
        expected_index_revision: 'i1',
        expected_worktree_revision: 'w1',
        patch: expect.stringContaining('+B') as unknown,
      }),
    )
    expect(tab(state, 'd').busy).toBe(false)
  })

  it('refuses unsaved buffers, missing guards and reverting staged changes', async () => {
    const state = setup('edited')
    await expect(applyChange(state, 'd', 'stage', RANGE)).resolves.toBe(false)
    expect(tab(state, 'd').error).toBe('Save the file before staging or reverting changes.')
    const clean = setup()
    tab(clean, 'd').indexRevision = null
    await expect(applyChange(clean, 'd', 'revert', RANGE)).resolves.toBe(false)
    tab(clean, 'd').indexRevision = 'i1'
    tab(clean, 'd').staged = true
    await expect(applyChange(clean, 'd', 'revert', RANGE)).resolves.toBe(false)
    await expect(applyChange(clean, 'f', 'stage', RANGE)).resolves.toBe(false)
    expect(runGitOperation).not.toHaveBeenCalled()
  })

  it('asks to reload the diff when Git moved on', async () => {
    const state = setup()
    vi.mocked(runGitOperation).mockRejectedValueOnce(
      new ApiRequestError(409, 'Stale', 'stale_document'),
    )
    await expect(applyChange(state, 'd', 'revert', RANGE)).resolves.toBe(false)
    expect(tab(state, 'd')).toMatchObject({ conflict: true, busy: false })
    expect(tab(state, 'd').error).toMatch(/Reload the diff/)
  })
})
