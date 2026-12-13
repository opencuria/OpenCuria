/** Graph commits for the git row and menu component tests. */
import type { GitCommit } from '@opencuria/chat-core/gitTypes'

export function graphCommit(hash: string, overrides: Partial<GitCommit> = {}): GitCommit {
  return {
    hash,
    message: `commit ${hash}`,
    author: 'Ada',
    timestamp: '2026-09-01T10:00:00Z',
    parents: [],
    ...overrides,
  }
}

/** The synthetic graph row of stash entry `stash@{index}`. */
export function stashCommit(index: number): GitCommit {
  const selector = `stash@{${String(index)}}`
  return graphCommit(`wip${String(index)}`, {
    message: 'WIP on main',
    stash: {
      selector,
      hash: `wip${String(index)}`,
      baseHash: 'base',
      message: 'WIP on main',
      author: 'Ada',
      authorEmail: 'ada@example.test',
      timestamp: '2026-09-01T10:00:00Z',
    },
  })
}
