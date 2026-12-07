import { beforeEach, describe, expect, it, vi } from 'vitest'

import { readEditorFile } from '@/services/editor.api'
import { readGitFileContent } from '@/services/git.api'
import { documentKey } from './model'
import { createEditorState, type EditorState } from './state'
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
} from './tabs'

vi.mock('@/services/editor.api', () => ({ readEditorFile: vi.fn() }))
vi.mock('@/services/git.api', () => ({ readGitFileContent: vi.fn() }))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

beforeEach(() => {
  vi.mocked(readEditorFile).mockReset()
  vi.mocked(readEditorFile).mockResolvedValue({
    path: '/workspace/a.ts',
    content: 'text',
    revision: 'r1',
  })
  vi.mocked(readGitFileContent).mockReset()
  vi.mocked(readGitFileContent).mockResolvedValue({
    ok: true,
    content: 'side',
    revision: 'x',
    exists: true,
  })
})

function ids(state: EditorState): string[] {
  return state.allTabs.value.map((tab) => tab.path)
}

describe('editor tabs', () => {
  it('opens a file once, loads its buffer and shows it', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/workspace/a.ts')
    await openFile(state, 'ws', '/workspace/a.ts')
    expect(ids(state)).toEqual(['/workspace/a.ts'])
    expect(readEditorFile).toHaveBeenCalledTimes(1)
    const [tab] = state.allTabs.value
    expect(state.workspaceId.value).toBe('ws')
    expect(state.activeIds.value['ws']).toBe(tab?.id)
    expect(state.visible.value['ws']).toBe(true)
    expect(state.documents.value.get(documentKey('ws', '/workspace/a.ts'))?.content).toBe('text')
  })

  it('shares one buffer between a file and its unstaged diff, not a staged one', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/r/a.ts')
    await openDiff(state, { workspaceId: 'ws', repoPath: '/r', path: 'a.ts' })
    await openDiff(state, {
      workspaceId: 'ws',
      repoPath: '/r',
      path: 'a.ts',
      staged: true,
      oldPath: 'old.ts',
    })
    const [file, unstaged, staged] = state.allTabs.value
    expect(unstaged?.documentKey).toBe(file?.documentKey)
    expect(staged?.documentKey).toBeNull()
    expect(staged?.oldPath).toBe('old.ts')
    expect(state.documents.value.size).toBe(1)
    await openCommitDiff(state, {
      workspaceId: 'ws',
      repoPath: '/r',
      path: 'a.ts',
      commitHash: 'abc',
    })
    await openCommitDiff(state, {
      workspaceId: 'ws',
      repoPath: '/r',
      path: 'a.ts',
      commitHash: 'abc',
    })
    expect(state.allTabs.value).toHaveLength(4)
    expect(state.allTabs.value[3]?.commitHash).toBe('abc')
  })

  it('switches between chat and editor and remembers preview choices', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/workspace/README.md')
    const id = state.allTabs.value[0]?.id ?? ''
    showChat(state)
    expect(state.visible.value['ws']).toBe(false)
    activateTab(state, id)
    expect(state.visible.value['ws']).toBe(true)
    setMarkdownPreview(state, id, false)
    expect(state.allTabs.value[0]?.markdownPreview).toBe(false)
    activateTab(state, 'unknown')
    expect(state.activeIds.value['ws']).toBe(id)
  })

  it('asks before closing unsaved edits and activates the neighbour', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/a')
    await openFile(state, 'ws', '/b')
    await openFile(state, 'ws', '/c')
    const [first, second, third] = state.allTabs.value.map((tab) => tab.id)
    activateTab(state, second ?? '')
    const buffer = state.documents.value.get(documentKey('ws', '/b'))
    if (buffer) buffer.content = 'edited'
    expect(closeTab(state, second ?? '')).toBe(false)
    expect(state.pendingCloseId.value).toBe(second)
    setWorkspace(state, 'ws')
    expect(state.pendingCloseId.value).toBe(second)
    expect(closeTab(state, second ?? '', true)).toBe(true)
    expect(state.pendingCloseId.value).toBeNull()
    expect(state.activeIds.value['ws']).toBe(third)
    expect(state.documents.value.has(documentKey('ws', '/b'))).toBe(false)
    expect(closeTab(state, third ?? '')).toBe(true)
    expect(state.activeIds.value['ws']).toBe(first)
    expect(closeTab(state, 'unknown')).toBe(false)
  })

  it('never closes a tab while it saves or works', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/a')
    const [tab] = state.allTabs.value
    const buffer = state.documents.value.get(documentKey('ws', '/a'))
    if (buffer) buffer.saving = true
    expect(closeTab(state, tab?.id ?? '')).toBe(false)
    if (buffer) buffer.saving = false
    if (tab) tab.busy = true
    expect(closeTab(state, tab?.id ?? '', true)).toBe(false)
  })

  it('resets everything and gives later tabs new ids', async () => {
    const state = createEditorState()
    await openFile(state, 'ws', '/a')
    const before = state.allTabs.value[0]?.id
    state.pendingCloseId.value = before ?? null
    setWorkspace(state, 'other')
    expect(state.pendingCloseId.value).toBeNull()
    reset(state)
    expect(state.allTabs.value).toEqual([])
    expect(state.documents.value.size).toBe(0)
    expect(state.workspaceId.value).toBeNull()
    await openFile(state, 'ws', '/a')
    expect(state.allTabs.value[0]?.id).not.toBe(before)
  })
})
