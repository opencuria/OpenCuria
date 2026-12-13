import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { useEditorStore } from './editor'
import { ApiRequestError } from '@opencuria/client/api'
import { readEditorFile, saveEditorFile } from '@/services/editor.api'
import { readGitFileContent, runGitOperation } from '@/services/git.api'
import {
  makeFileLink,
  resetWorkspaceFiles,
  workspaceFiles,
} from '@/services/workspaceFiles.fixtures'
import { onEditorModelDisposal } from '@/lib/editorModelLifecycle'
import { present } from '@/components/queries.fixtures'
import { makeRepoSnapshot } from './git.fixtures'

vi.mock('@/services/editor.api', () => ({
  readEditorFile: vi.fn(),
  saveEditorFile: vi.fn(),
}))
vi.mock('@/services/git.api', () => ({
  readGitFileContent: vi.fn(),
  runGitOperation: vi.fn(),
}))
vi.mock('@/services/workspaceFiles', () => import('@/services/workspaceFiles.fixtures'))

const files = workspaceFiles()

const WS = 'ws-1'
const REPO = '/workspace/repo'
const FILE = `${REPO}/a.txt`
const range = { originalStart: 1, originalEnd: 2, modifiedStart: 1, modifiedEnd: 2 }

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((yes, no) => {
    resolve = yes
    reject = no
  })
  return { promise, resolve, reject }
}

function content(path = FILE, text = 'before\n', revision = 'worktree-1') {
  return { path, content: text, revision }
}

beforeEach(() => {
  vi.resetAllMocks()
  resetWorkspaceFiles()
  setActivePinia(createPinia())
  vi.mocked(readEditorFile).mockImplementation((_ws, path) => Promise.resolve(content(path)))
  vi.mocked(saveEditorFile).mockImplementation((_ws, path, text) =>
    Promise.resolve(content(path, text, 'worktree-2')),
  )
  vi.mocked(readGitFileContent).mockImplementation((_ws, { revision }) =>
    Promise.resolve({
      ok: true,
      content: revision === 'worktree' ? 'after\n' : revision === 'index' ? 'before\n' : 'head\n',
      revision: `${revision}-1`,
      exists: true,
    }),
  )
  vi.mocked(runGitOperation).mockResolvedValue({ ok: true, snapshot: makeRepoSnapshot() })
})

describe('editor workspace tabs and shared buffers', () => {
  it('never reuses a logged-out document model even if the same file reopens immediately', async () => {
    const dispose = vi.fn()
    const stop = onEditorModelDisposal(dispose)
    const store = useEditorStore()
    try {
      await store.openFile(WS, FILE)
      const previousId = present(store.activeTab).id
      store.reset()
      const reopen = store.openFile(WS, FILE)
      const nextId = present(store.activeTab).id
      expect(nextId).not.toBe(previousId)
      await nextTick()
      await reopen
      expect(dispose).toHaveBeenCalledExactlyOnceWith(previousId)
      expect(present(store.activeTab).id).toBe(nextId)
    } finally {
      stop()
    }
  })

  it('retains open tabs, active selection and unsaved edits across workspace changes', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const first = present(store.activeTab).id
    store.updateContent(first, 'unsaved\n')
    await store.openFile(WS, `${REPO}/b.txt`)
    const second = present(store.activeTab).id
    expect(store.tabs).toHaveLength(2)
    store.activateTab(first)
    await store.openFile('ws-2', FILE)
    expect(store.tabs).toHaveLength(1)
    expect(present(store.activeTab).content).toBe('before\n')
    store.setWorkspace(WS)
    expect(present(store.activeTab).id).toBe(first)
    expect(present(store.activeTab).content).toBe('unsaved\n')
    expect(present(store.activeTab).dirty).toBe(true)
    store.showChat()
    expect(store.isOpen).toBe(false)
    store.activateTab(second)
    expect(store.isOpen).toBe(true)
  })

  it('aborts closed reads and prevents stale content from replacing a reopened tab', async () => {
    const read = deferred<ReturnType<typeof content>>()
    vi.mocked(readEditorFile).mockReturnValueOnce(read.promise)
    const store = useEditorStore()
    const oldOpen = store.openFile(WS, FILE)
    const signal = present(present(vi.mocked(readEditorFile).mock.calls[0])[2])
    expect(store.closeTab(present(store.activeTab).id)).toBe(true)
    expect(signal.aborted).toBe(true)
    await store.openFile(WS, FILE)
    read.resolve(content(FILE, 'stale'))
    await oldOpen
    expect(present(store.activeTab).content).toBe('before\n')
    store.reset()
    expect(store.tabs).toEqual([])
    expect(store.hasUnsavedChanges).toBe(false)
    expect(store.workspaceId).toBeNull()
  })
})

describe('editor safe saves', () => {
  it('saves exact content with its revision and clears the dirty marker', async () => {
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const id = present(store.activeTab).id
    store.updateContent(id, 'Ä\r\nno final newline')
    expect(await store.saveTab(id)).toBe(true)
    expect(saveEditorFile).toHaveBeenCalledWith(WS, FILE, 'Ä\r\nno final newline', 'worktree-1')
    expect(store.activeTab).toMatchObject({ dirty: false, revision: 'worktree-2', saving: false })
  })

  it('preserves edits typed during an in-flight save and prevents closing them', async () => {
    const save = deferred<ReturnType<typeof content>>()
    vi.mocked(saveEditorFile).mockReturnValueOnce(save.promise)
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const id = present(store.activeTab).id
    store.updateContent(id, 'first edit')
    const pending = store.saveTab(id)
    store.updateContent(id, 'later edit')
    expect(store.closeTab(id, true)).toBe(false)
    save.resolve(content(FILE, 'first edit', 'saved-first'))
    expect(await pending).toBe(false)
    expect(store.activeTab).toMatchObject({
      content: 'later edit',
      savedContent: 'first edit',
      dirty: true,
      revision: 'saved-first',
    })
    expect(await store.saveTab(id)).toBe(true)
    expect(saveEditorFile).toHaveBeenLastCalledWith(WS, FILE, 'later edit', 'saved-first')
  })

  it('keeps drafts on external conflicts and requires explicit discard before reload', async () => {
    vi.mocked(saveEditorFile).mockRejectedValueOnce(
      new ApiRequestError(409, 'Changed', 'stale_document'),
    )
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    const id = present(store.activeTab).id
    store.updateContent(id, 'my draft')
    expect(await store.saveTab(id)).toBe(false)
    expect(store.activeTab).toMatchObject({ content: 'my draft', dirty: true, conflict: true })
    expect(await store.reloadTab(id)).toBe(false)
    expect(readEditorFile).toHaveBeenCalledTimes(1)
    vi.mocked(readEditorFile).mockResolvedValueOnce(
      content(FILE, 'external edit', 'external-version'),
    )
    expect(await store.reloadTab(id, true)).toBe(true)
    expect(store.activeTab).toMatchObject({
      content: 'external edit',
      dirty: false,
      conflict: false,
    })
  })
})

describe('editor Git diffs and partial operations', () => {
  it('stages a hunk using both snapshot revisions and refreshes open files', async () => {
    const store = useEditorStore()
    await store.openDiff({ workspaceId: WS, repoPath: REPO, path: 'a.txt' })
    expect(readEditorFile).not.toHaveBeenCalled()
    expect(await store.applyChange(present(store.activeTab).id, 'stage', range)).toBe(true)
    expect(runGitOperation).toHaveBeenCalledWith(WS, {
      operation: 'stage_patch',
      repo_path: REPO,
      path: 'a.txt',
      patch: '@@ -1,1 +1,1 @@\n-before\n+after\n',
      expected_index_revision: 'index-1',
      expected_worktree_revision: 'worktree-1',
    })
    expect(present(store.activeTab).busy).toBe(false)
  })

  it('blocks unsaved staging and uses the saved revision on a later operation', async () => {
    const store = useEditorStore()
    await store.openDiff({ workspaceId: WS, repoPath: REPO, path: 'a.txt' })
    const id = present(store.activeTab).id
    store.updateContent(id, 'draft\n')
    expect(await store.applyChange(id, 'stage', range)).toBe(false)
    expect(runGitOperation).not.toHaveBeenCalled()
    expect(await store.saveTab(id)).toBe(true)
    expect(await store.applyChange(id, 'stage', range)).toBe(true)
    expect(runGitOperation).toHaveBeenCalledWith(
      WS,
      expect.objectContaining({ expected_worktree_revision: 'worktree-2' }),
    )
  })

  it('unstages selected staged hunks and surfaces stale patch errors', async () => {
    const store = useEditorStore()
    await store.openDiff({ workspaceId: WS, repoPath: REPO, path: 'a.txt', staged: true })
    const id = present(store.activeTab).id
    vi.mocked(runGitOperation).mockRejectedValueOnce(
      new ApiRequestError(409, 'Changed', 'stale_document'),
    )
    expect(await store.applyChange(id, 'stage', range)).toBe(false)
    expect(runGitOperation).toHaveBeenCalledWith(
      WS,
      expect.objectContaining({ operation: 'unstage_patch' }),
    )
    expect(store.activeTab).toMatchObject({ conflict: true, busy: false })
    expect(await store.applyChange(id, 'revert', range)).toBe(false)
  })
})

describe('editor previews', () => {
  it.each([
    ['/workspace/image.png', 'image', 'image/png'],
    ['/workspace/spec.pdf', 'pdf', 'application/pdf'],
  ] as const)(
    'streams %s from its signed link without editable text',
    async (path, mediaType, mimeType) => {
      const store = useEditorStore()
      await store.openFile(WS, path)
      expect(readEditorFile).not.toHaveBeenCalled()
      expect(files.readBytes).not.toHaveBeenCalled()
      expect(store.activeTab).toMatchObject({
        mediaType,
        mimeType,
        contentUrl: `https://files.test/content${path}`,
        readOnly: true,
        size: 1024,
      })
      store.updateContent(present(store.activeTab).id, 'bad overwrite')
      expect(present(store.activeTab).dirty).toBe(false)
      expect(await store.saveTab(present(store.activeTab).id)).toBe(false)

      // Reloading asks for a fresh link; an unchanged file keeps its preview URL.
      files.link.mockResolvedValueOnce(makeFileLink(path, { contentUrl: 'https://files.test/new' }))
      await store.reloadTab(present(store.activeTab).id)
      expect(files.forget).toHaveBeenCalledWith(WS, path)
      expect(files.link).toHaveBeenCalledTimes(2)
      expect(present(store.activeTab).contentUrl).toBe(`https://files.test/content${path}`)
      files.link.mockResolvedValueOnce(
        makeFileLink(path, { contentUrl: 'https://files.test/new', modifiedAt: 1_800_000_000 }),
      )
      await store.reloadTab(present(store.activeTab).id)
      expect(present(store.activeTab).contentUrl).toBe('https://files.test/new')
    },
  )

  it('allows only readonly preview for oversized text and never saves truncated bytes', async () => {
    vi.mocked(readEditorFile).mockRejectedValueOnce(
      new ApiRequestError(413, 'Too large', 'file_too_large'),
    )
    files.readBytes.mockResolvedValue({
      link: makeFileLink(FILE, { size: 9_000_000 }),
      bytes: new TextEncoder().encode('preview'),
      truncated: true,
    })
    files.link.mockResolvedValue(makeFileLink(FILE, { size: 9_000_000 }))
    const store = useEditorStore()
    await store.openFile(WS, FILE)
    expect(files.readBytes).toHaveBeenCalledWith(WS, FILE, {
      maxBytes: 1024 * 1024,
      signal: expect.any(AbortSignal),
    })
    expect(store.activeTab).toMatchObject({
      mediaType: 'text',
      content: 'preview',
      truncated: true,
      readOnly: true,
      size: 9_000_000,
      previewBytes: 7,
    })
    expect(await store.saveTab(present(store.activeTab).id)).toBe(false)
    expect(saveEditorFile).not.toHaveBeenCalled()
  })
})
