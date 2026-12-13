/** The git store as git component tests start and read it. */
import { assert } from 'vitest'
import { useGitStore } from '@/stores/git'

type GitStore = ReturnType<typeof useGitStore>

/** The git store bound to `workspace-1` after its first refresh. */
export async function boundGitStore(): Promise<GitStore> {
  const store = useGitStore()
  store.bind('workspace-1', false)
  await store.refresh()
  return store
}

/** The newest commit of the current repository. */
export function headCommit(store: GitStore) {
  const commit = store.currentRepo?.commits[0]
  assert.exists(commit, 'The current repository has no commits')
  return commit
}

/** The details of the expanded commit. */
export function expandedDetails(store: GitStore) {
  const details = store.expandedCommitDetails
  assert.exists(details, 'No commit is expanded')
  return details
}
