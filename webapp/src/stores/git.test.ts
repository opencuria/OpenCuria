import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import * as gitApi from '@/services/git.api'
import { useGitStore } from './git'
import { useEditorStore } from './editor'
import { makeCommitDetails, makeRawChange, makeRepoSnapshot, setupGitRepos } from './git.fixtures'
import type { RawGitRepoSnapshot } from '@opencuria/chat-core/gitTypes'

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock('@/services/git.api', () => ({
  generateGitCommitMessage: vi.fn(),
  getGitCommitDetails: vi.fn(),
  getGitHistory: vi.fn(),
  getGitRepo: vi.fn(),
  getGitRepos: vi.fn(),
  runGitOperation: vi.fn(),
}))

const getRepos = vi.mocked(gitApi.getGitRepos)
const getRepo = vi.mocked(gitApi.getGitRepo)
const getDetails = vi.mocked(gitApi.getGitCommitDetails)
const runOp = vi.mocked(gitApi.runGitOperation)

function setRepos(repos: RawGitRepoSnapshot[]): void {
  setupGitRepos(getRepos, getRepo, vi.mocked(gitApi.getGitHistory), repos)
}

async function bindWith(repos = [makeRepoSnapshot()], workspaceId = 'ws-1') {
  setRepos(repos)
  const store = useGitStore()
  store.bind(workspaceId, false)
  await store.refresh()
  return store
}

const docs = makeRepoSnapshot({ id: '/workspace/docs', path: '/workspace/docs', name: 'docs' })

describe('git store', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getDetails.mockImplementation(async (_ws, repo, hash) => ({
      ok: true,
      repo_path: repo,
      details: makeCommitDetails(hash),
    }))
    runOp.mockImplementation(
      async (_ws, payload) =>
        ({
          ok: true,
          snapshot: makeRepoSnapshot(),
          repo_path: '/workspace/repo-app',
          operation: payload.operation,
        }) as never,
    )
  })

  it('mirrors the controller snapshot of the bound workspace', async () => {
    const store = await bindWith([makeRepoSnapshot(), docs])
    expect(getRepos).toHaveBeenCalledWith('ws-1')
    expect(store.repos).toHaveLength(2)
    expect(store.currentRepo?.id).toBe('/workspace/repo-app')
    expect(store.currentBranch).toMatchObject({ name: 'main', upstream: 'origin/main' })
    expect(store.stagedChanges.map((c) => c.path)).toEqual(['webapp/src/stores/git.ts'])
    expect(store.refGroupsFor('f4a9c21')[0]?.local).toMatchObject({ name: 'main', current: true })
  })

  it('splits both sides of a path and keeps conflicts uncommittable', async () => {
    const store = await bindWith([
      makeRepoSnapshot({
        changes: [
          makeRawChange('both.ts', { staged: true, staged_kind: 'M', unstaged: 'M' }),
          makeRawChange('conflict.ts', {
            status: 'U',
            staged: true,
            staged_kind: 'U',
            unstaged: 'U',
            conflict: 'UU',
          }),
        ],
      }),
    ])
    expect(store.stagedChanges.map((c) => c.path)).toEqual(['both.ts'])
    expect(store.unstagedChanges.map((c) => c.path)).toEqual(['both.ts', 'conflict.ts'])
    expect(store.bulkUnstagedPaths).toEqual(['both.ts'])
  })

  it.each([
    [2, 0, 'origin/main', 'push'],
    [2, 3, 'origin/main', 'sync'],
    [0, 1, 'origin/main', 'pull'],
    [0, 0, 'origin/main', 'none'],
    [0, 0, null, 'publish'],
  ] as const)(
    'suggests the remote action for ahead %i behind %i upstream %s',
    async (ahead, behind, upstream, action) => {
      const store = await bindWith([
        makeRepoSnapshot({
          branches: [{ name: 'main', tip_hash: 'f4a9c21', upstream, ahead, behind }],
        }),
      ])
      expect(store.suggestedRemoteAction).toBe(action)
    },
  )

  it('keeps the diff on an existing side after snapshots and closes it on repo switches', async () => {
    const both = makeRawChange('both.ts', { staged: true, staged_kind: 'M', unstaged: 'M' })
    const store = await bindWith([makeRepoSnapshot({ changes: [both] }), docs])
    vi.spyOn(useEditorStore(), 'openDiff').mockResolvedValue()
    await store.openDiff('both.ts', true)

    runOp.mockResolvedValueOnce({
      ok: true,
      snapshot: makeRepoSnapshot({ changes: [makeRawChange('both.ts', { unstaged: 'M' })] }),
    } as never)
    await store.unstage('both.ts')
    expect(store.viewingDiffStaged).toBe(false)

    store.selectRepo('/workspace/docs')
    expect(store.viewingDiffPath).toBeNull()
    await vi.waitFor(() => expect(getRepo).toHaveBeenCalledWith('ws-1', '/workspace/docs'))
  })

  it('drops stale results on workspace switches and resets cleanly', async () => {
    const store = useGitStore()
    let resolve!: (value: Awaited<ReturnType<typeof gitApi.getGitRepos>>) => void
    getRepos.mockReturnValueOnce(new Promise((r) => (resolve = r)))
    store.bind('ws-1', true)
    setRepos([docs])
    store.bind('ws-2', false)
    await store.refresh()
    resolve({ ok: true, repos: [] })
    await Promise.resolve()
    expect(store.workspaceId).toBe('ws-2')
    expect(store.currentRepo?.path).toBe('/workspace/docs')

    store.reset()
    expect(store.workspaceId).toBeNull()
    expect(store.repos).toEqual([])
    expect(store.viewingDiffPath).toBeNull()
    expect(await store.stage('a.ts')).toBe(false)
    expect(await store.refresh()).toBe(false)
  })
})
