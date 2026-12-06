/** Reading the two sides of a diff tab from Git. */
import type { RawGitFileContent } from '@opencuria/chat-core/gitTypes'
import { readGitFileContent } from '@/services/git.api'
import type { EditorTabState } from './model'

/** The repository file a diff compares; `oldPath` names it on the original side. */
interface DiffFile {
  workspaceId: string
  repoPath: string
  path: string
  oldPath: string
}

export type DiffSource =
  | { kind: 'commit'; file: DiffFile; commitHash: string }
  | { kind: 'worktree'; file: DiffFile; staged: boolean }

interface CommitDiff {
  kind: 'commit'
  original: string
  modified: string
}

interface WorktreeDiff {
  kind: 'worktree'
  original: string
  modified: string
  indexRevision: string
  worktreeRevision: string
  headRevision: string | null
  /** The worktree side, which a clean shared buffer follows. */
  worktree: RawGitFileContent
}

type DiffRead = CommitDiff | WorktreeDiff

/** Where a diff tab reads its sides, or null when it has no repository or commit. */
export function diffSource(tab: EditorTabState): DiffSource | null {
  if (!tab.repoPath) return null
  const file = {
    workspaceId: tab.workspaceId,
    repoPath: tab.repoPath,
    path: tab.path,
    oldPath: tab.oldPath,
  }
  if (tab.kind !== 'commit') return { kind: 'worktree', file, staged: tab.staged }
  return tab.commitHash ? { kind: 'commit', file, commitHash: tab.commitHash } : null
}

function readSide(
  file: DiffFile,
  path: string,
  revision: string,
  signal: AbortSignal,
): Promise<RawGitFileContent> {
  return readGitFileContent(file.workspaceId, { repoPath: file.repoPath, path, revision }, signal)
}

async function readCommitDiff(
  file: DiffFile,
  commitHash: string,
  signal: AbortSignal,
): Promise<CommitDiff> {
  const [original, modified] = await Promise.all([
    readSide(file, file.oldPath, `${commitHash}^`, signal),
    readSide(file, file.path, commitHash, signal),
  ])
  return { kind: 'commit', original: original.content, modified: modified.content }
}

/** Unstaged: index against worktree. Staged: HEAD (at the old path) against index. */
async function readWorktreeDiff(
  file: DiffFile,
  staged: boolean,
  signal: AbortSignal,
): Promise<WorktreeDiff> {
  const [index, worktree, head] = await Promise.all([
    readSide(file, file.path, 'index', signal),
    readSide(file, file.path, 'worktree', signal),
    staged ? readSide(file, file.oldPath, 'head', signal) : Promise.resolve(null),
  ])
  return {
    kind: 'worktree',
    original: head ? head.content : index.content,
    modified: staged ? index.content : worktree.content,
    indexRevision: index.revision,
    worktreeRevision: worktree.revision,
    headRevision: head?.revision ?? null,
    worktree,
  }
}

export function readDiff(source: DiffSource, signal: AbortSignal): Promise<DiffRead> {
  return source.kind === 'commit'
    ? readCommitDiff(source.file, source.commitHash, signal)
    : readWorktreeDiff(source.file, source.staged, signal)
}
