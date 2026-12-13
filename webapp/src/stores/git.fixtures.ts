/**
 * Shared productive git fixtures for store + component tests.
 *
 * Builds snake_case backend payloads and exposes both the raw shapes and
 * the normalized domain expectations. Mocking happens at the `git.api`
 * boundary (`vi.mock('@/services/git.api')`) — never against the real API.
 */

import type { Mock } from 'vitest'
import type {
  RawGitChange,
  RawGitCommit,
  RawGitCommitDetails,
  RawGitCommitFile,
  RawGitRepoSnapshot,
  RawGitRepoSummary,
} from '@opencuria/chat-core/gitTypes'
import { definedProps } from '@/lib/utils'

export function makeCommitFile(
  path: string,
  overrides: Partial<RawGitCommitFile> = {},
): RawGitCommitFile {
  return {
    old_path: path,
    new_path: path,
    status: 'M',
    additions: 3,
    deletions: 1,
    ...overrides,
  }
}

export function makeRawCommit(hash: string, overrides: Partial<RawGitCommit> = {}): RawGitCommit {
  return {
    hash,
    message: `commit ${hash}`,
    body: '',
    author: 'Timo Kamphaus',
    author_email: 'timo@opencuria.local',
    timestamp: `2026-09-0${String((hash.charCodeAt(0) % 8) + 1)}T10:00:00Z`,
    author_date: `2026-09-0${String((hash.charCodeAt(0) % 8) + 1)}T10:00:00Z`,
    committer: 'Timo Kamphaus',
    committer_email: 'timo@opencuria.local',
    committer_date: `2026-09-0${String((hash.charCodeAt(0) % 8) + 1)}T10:00:00Z`,
    parents: [],
    ...overrides,
  }
}

export function makeRawChange(path: string, overrides: Partial<RawGitChange> = {}): RawGitChange {
  return {
    path,
    old_path: null,
    status: 'M',
    staged: false,
    staged_kind: null,
    unstaged: 'M',
    conflict: null,
    ...overrides,
  }
}

interface RepoFixtureOptions {
  id?: string
  name?: string
  path?: string
  currentBranch?: string | null
  headHash?: string | null
  commits?: RawGitCommit[]
  stashes?: RawGitRepoSnapshot['stashes']
  changes?: RawGitChange[]
  hasMore?: boolean
  branches?: RawGitRepoSnapshot['branches']
  mergeState?: Partial<RawGitRepoSnapshot['merge_state']>
  remotes?: string[]
  defaultRemote?: string | null
}

/** `value`, or `fallback` when it was not given (null is kept). */
function orDefault<T>(value: T | undefined, fallback: T): T {
  return value === undefined ? fallback : value
}

function defaultBranches(head: string | null): NonNullable<RawGitRepoSnapshot['branches']> {
  return [
    { name: 'main', tip_hash: head ?? 'f4a9c21', upstream: 'origin/main', ahead: 2, behind: 0 },
    { name: 'feature/git-panel', tip_hash: 'g5h1k83', upstream: null, ahead: 0, behind: 0 },
  ]
}

function defaultCommits(): RawGitCommit[] {
  return [
    // All-branch history (like vscode-git-graph): the backend delivers
    // commits across every ref, so both branch tips are present.
    makeRawCommit('f4a9c21', { message: 'Fix terminal resize flicker', parents: ['e8b7d3a'] }),
    makeRawCommit('e8b7d3a', { message: 'Polish settings sheet spacing', parents: ['9c2f1e7'] }),
    makeRawCommit('9c2f1e7', {
      message: "Merge branch 'feature/login-form'",
      parents: ['3d8e5b2', 'b7c4a19'],
    }),
    makeRawCommit('g5h1k83', { message: 'Add git panel layout', parents: ['9c2f1e7'] }),
  ]
}

function defaultChanges(): RawGitChange[] {
  return [
    makeRawChange('webapp/src/stores/git.ts', {
      status: 'A',
      staged: true,
      staged_kind: 'A',
      unstaged: null,
    }),
    makeRawChange('webapp/src/lib/gitGraph.ts', {
      status: 'M',
      staged: false,
      staged_kind: null,
      unstaged: 'M',
    }),
  ]
}

function mergeState(
  state: Partial<RawGitRepoSnapshot['merge_state']> | undefined,
): NonNullable<RawGitRepoSnapshot['merge_state']> {
  return {
    merging: state?.merging === true,
    rebasing: state?.rebasing === true,
    cherry_picking: state?.cherry_picking === true,
  }
}

export function makeRepoSnapshot(options: RepoFixtureOptions = {}): RawGitRepoSnapshot {
  const path = options.path ?? '/workspace/repo-app'
  const head = orDefault(options.headHash, 'f4a9c21')
  return {
    id: orDefault(options.id, path),
    name: orDefault(options.name, path.split('/').pop() ?? 'repo-app'),
    path,
    current_branch: orDefault(options.currentBranch, 'main'),
    head_hash: head,
    branches: options.branches ?? defaultBranches(head),
    remote_refs: [{ name: 'origin/main', tip_hash: '9c2f1e7' }],
    remotes: orDefault(options.remotes, ['origin']),
    default_remote: orDefault(options.defaultRemote, 'refs/remotes/origin/HEAD'),
    upstream: 'origin/main',
    ahead: 2,
    behind: 0,
    merge_state: mergeState(options.mergeState),
    commits: orDefault(options.commits, defaultCommits()),
    has_more: orDefault(options.hasMore, false),
    history_skip: 0,
    history_limit: 50,
    stashes: options.stashes ?? [],
    changes: orDefault(options.changes, defaultChanges()),
  }
}

export function makeCommitDetails(
  hash: string,
  overrides: Partial<RawGitCommitDetails> = {},
): RawGitCommitDetails {
  return {
    hash,
    message: `commit ${hash}`,
    body: '',
    parents: ['parent-1'],
    author: 'Timo Kamphaus',
    author_email: 'timo@opencuria.local',
    author_date: '2026-09-05T10:00:00Z',
    committer: 'Timo Kamphaus',
    committer_email: 'timo@opencuria.local',
    committer_date: '2026-09-05T10:00:00Z',
    file_changes: [makeCommitFile('webapp/src/stores/git.ts')],
    ...overrides,
  }
}

/**
 * Wire summaries + detail snapshots + paged history for the lazy git API
 * Accepts raw snapshots; summaries are derived automatically and
 * getGitHistory slices the fixture commits.
 */
export function setupGitRepos(
  getRepos: Mock,
  getRepo: Mock,
  getHistory: Mock,
  repos: RawGitRepoSnapshot[],
): void {
  getRepos.mockResolvedValue({
    ok: true,
    repos: repos.map(
      ({ id, name, path, current_branch, head_hash }): RawGitRepoSummary => ({
        id,
        name,
        path,
        ...definedProps({ current_branch, head_hash }),
      }),
    ),
  })
  getRepo.mockImplementation((_ws: string, repoPath: string) => {
    const found = repos.find((r) => r.path === repoPath) ?? repos[0] ?? makeRepoSnapshot()
    return Promise.resolve({ ok: true, snapshot: { ...found } })
  })
  getHistory.mockImplementation(
    (_ws: string, repoPath: string, opts?: { skip?: number; limit?: number }) => {
      const found = repos.find((r) => r.path === repoPath) ?? repos[0] ?? makeRepoSnapshot()
      const skip = opts?.skip ?? 0
      const limit = opts?.limit ?? 50
      const commits = (found.commits ?? []).slice(skip, skip + limit)
      return Promise.resolve({
        ok: true,
        repo_path: repoPath,
        commits,
        has_more: (found.commits ?? []).length > skip + commits.length || found.has_more,
        history_skip: skip,
        history_limit: limit,
      })
    },
  )
}
