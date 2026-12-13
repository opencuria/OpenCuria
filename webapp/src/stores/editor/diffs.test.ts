import { beforeEach, describe, expect, it, vi } from 'vitest'

import { readGitFileContent } from '@/services/git.api'
import { diffSource, readDiff, type DiffSource } from './diffs'
import { createTabState } from './model'

vi.mock('@/services/git.api', () => ({ readGitFileContent: vi.fn() }))

const signal = new AbortController().signal
const FILE = { workspaceId: 'ws', repoPath: '/r', path: 'new.ts', oldPath: 'old.ts' }

beforeEach(() => {
  vi.mocked(readGitFileContent).mockReset()
  vi.mocked(readGitFileContent).mockImplementation((_ws, file) =>
    Promise.resolve({
      ok: true,
      content: `${file.path}@${file.revision}`,
      revision: `rev-${file.revision}`,
      exists: true,
    }),
  )
})

describe('diffSource', () => {
  it('reads worktree diffs from the repository and commits from their hash', () => {
    const spec = { id: 't', workspaceId: 'ws', path: 'new.ts', repoPath: '/r', oldPath: 'old.ts' }
    expect(diffSource(createTabState({ ...spec, kind: 'diff', staged: true }, null))).toEqual({
      kind: 'worktree',
      file: FILE,
      staged: true,
    })
    expect(
      diffSource(createTabState({ ...spec, kind: 'commit', commitHash: 'abc' }, null)),
    ).toEqual({
      kind: 'commit',
      file: FILE,
      commitHash: 'abc',
    })
    expect(diffSource(createTabState({ ...spec, kind: 'commit' }, null))).toBeNull()
    expect(
      diffSource(createTabState({ id: 't', workspaceId: 'ws', kind: 'file', path: '/a' }, null)),
    ).toBeNull()
  })
})

describe('readDiff', () => {
  it('compares a commit with its parent at the old path', async () => {
    const source: DiffSource = { kind: 'commit', file: FILE, commitHash: 'abc' }
    await expect(readDiff(source, signal)).resolves.toEqual({
      kind: 'commit',
      original: 'old.ts@abc^',
      modified: 'new.ts@abc',
    })
    expect(readGitFileContent).toHaveBeenCalledWith(
      'ws',
      { repoPath: '/r', path: 'old.ts', revision: 'abc^' },
      signal,
    )
  })

  it('compares index and worktree for unstaged changes', async () => {
    const diff = await readDiff({ kind: 'worktree', file: FILE, staged: false }, signal)
    expect(diff).toMatchObject({
      original: 'new.ts@index',
      modified: 'new.ts@worktree',
      indexRevision: 'rev-index',
      worktreeRevision: 'rev-worktree',
      headRevision: null,
    })
    expect(readGitFileContent).toHaveBeenCalledTimes(2)
  })

  it('compares HEAD at the old path with the index for staged changes', async () => {
    const diff = await readDiff({ kind: 'worktree', file: FILE, staged: true }, signal)
    expect(diff).toMatchObject({
      original: 'old.ts@head',
      modified: 'new.ts@index',
      headRevision: 'rev-head',
    })
  })

  it('fails when a side cannot be read', async () => {
    vi.mocked(readGitFileContent).mockRejectedValueOnce(new Error('No such revision'))
    await expect(
      readDiff({ kind: 'commit', file: FILE, commitHash: 'abc' }, signal),
    ).rejects.toThrow('No such revision')
  })
})
