/**
 * Stand-in for `@/services/git.api` in git component tests:
 * `vi.mock('@/services/git.api', () => import('./gitApi.fixtures'))`.
 * `serveGitRepos` answers with one repository snapshot and lets every
 * commit detail and operation request succeed.
 */
import { vi } from 'vitest'
import type * as gitApi from '@/services/git.api'
import { makeCommitDetails, makeRepoSnapshot, setupGitRepos } from '@/stores/git.fixtures'
import type { RawGitRepoSnapshot } from '@opencuria/chat-core/gitTypes'

export const generateGitCommitMessage = vi.fn<typeof gitApi.generateGitCommitMessage>()
export const getGitCommitDetails = vi.fn<typeof gitApi.getGitCommitDetails>()
export const getGitHistory = vi.fn<typeof gitApi.getGitHistory>()
export const getGitRepo = vi.fn<typeof gitApi.getGitRepo>()
export const getGitRepos = vi.fn<typeof gitApi.getGitRepos>()
export const runGitOperation = vi.fn<typeof gitApi.runGitOperation>()

export function serveGitRepos(repos: RawGitRepoSnapshot[] = [makeRepoSnapshot()]): void {
  setupGitRepos(getGitRepos, getGitRepo, getGitHistory, repos)
  getGitCommitDetails.mockImplementation((_workspace, repo, hash) =>
    Promise.resolve({ ok: true, repo_path: repo, details: makeCommitDetails(hash) }),
  )
  runGitOperation.mockImplementation((_workspace, payload) =>
    Promise.resolve({
      ok: true,
      snapshot: makeRepoSnapshot(),
      repo_path: '/workspace/repo-app',
      operation: payload.operation,
    }),
  )
}

/** Keep the next operation pending; the returned function lets it succeed. */
export function holdNextOperation(): () => void {
  let release = (): void => undefined
  runGitOperation.mockReturnValueOnce(
    new Promise((resolve) => {
      release = () => {
        resolve({ ok: true, snapshot: makeRepoSnapshot(), repo_path: '/workspace/repo-app' })
      }
    }),
  )
  return () => {
    release()
  }
}
