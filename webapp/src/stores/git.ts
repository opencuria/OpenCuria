/**
 * Git store — webapp adapter of the shared `GitController`
 * (`@opencuria/chat-core/gitController`) for the side-panel Git tab.
 *
 * The controller owns loading, polling, serialized mutations and commit
 * details of the bound workspace. This store mirrors its immutable snapshot
 * and adds web-only view state: the working or commit diff opened in the
 * editor, the commit details height and grouped ref badges.
 */

import { defineStore } from 'pinia'
import { computed, ref, shallowRef, watch, type Ref, type ShallowRef } from 'vue'
import { GitController } from '@opencuria/chat-core/gitController'
import {
  INITIAL_GIT_SNAPSHOT,
  selectedGitRepo,
  type GitSnapshot,
  type GitTransport,
} from '@opencuria/chat-core/gitSnapshot'
import {
  bulkUnstagedGitPaths,
  commitDetailsKey,
  currentGitBranch,
  gitRefTagsByHash,
  stagedGitChanges,
  suggestRemoteAction,
  unstagedGitChanges,
} from '@opencuria/chat-core/gitModel'
import { groupRefTags, type GitRefGroup } from '@opencuria/chat-core/gitRefGroups'
import type { GitCommitDetails, GitCommitFile, GitRepo } from '@opencuria/chat-core/gitTypes'
import {
  generateGitCommitMessage,
  getGitCommitDetails,
  getGitHistory,
  getGitRepo,
  getGitRepos,
  readGitFileContent,
  readGitFileLink,
  runGitOperation,
} from '@/services/git.api'
import { useNotificationStore } from '@/stores/notifications'
import { useEditorStore } from '@/stores/editor'
import {
  STORED,
  STORED_FAMILIES,
  readStored,
  storedFamilyKey,
  writeStored,
} from '@/lib/browserStorage'

const CDV_HEIGHT_DEFAULT = 250
const CDV_HEIGHT_MIN = 120
const CDV_HEIGHT_MAX = 600

function loadCdvHeight(): number {
  try {
    const parsed = Number.parseInt(readStored(STORED.commitDetailsHeight) ?? '', 10)
    if (!Number.isFinite(parsed)) return CDV_HEIGHT_DEFAULT
    return Math.min(CDV_HEIGHT_MAX, Math.max(CDV_HEIGHT_MIN, parsed))
  } catch {
    return CDV_HEIGHT_DEFAULT
  }
}

/** REST port; bindings resolve per call so tests can mock single functions. */
const transport: GitTransport = {
  repos: (workspaceId) => getGitRepos(workspaceId),
  repo: (workspaceId, repoPath) => getGitRepo(workspaceId, repoPath),
  history: (workspaceId, repoPath, options) => getGitHistory(workspaceId, repoPath, options),
  commitDetails: (workspaceId, repoPath, hash) => getGitCommitDetails(workspaceId, repoPath, hash),
  operation: (workspaceId, payload) => runGitOperation(workspaceId, payload),
  commitMessage: (workspaceId, repoPath) => generateGitCommitMessage(workspaceId, repoPath),
  fileContent: (workspaceId, file) => readGitFileContent(workspaceId, file),
  fileLink: (workspaceId, file) => readGitFileLink(workspaceId, file),
}

/** The controller's mirrored snapshot and the workspace it is bound to. */
interface BindingState {
  snapshot: ShallowRef<GitSnapshot>
  /** Workspace the store is bound to (null after `reset`). */
  workspaceId: Ref<string | null>
}

/** The controller bound to one workspace, mirrored into the immutable snapshot ref. */
function createBinding(state: BindingState, onUnbind: () => void) {
  const notifications = useNotificationStore()
  const holder: { controller: GitController | null; unsubscribe: (() => void) | null } = {
    controller: null,
    unsubscribe: null,
  }
  const { snapshot, workspaceId } = state

  function connect(id: string): GitController {
    const key = storedFamilyKey(STORED_FAMILIES.gitRepository, id)
    const bound = new GitController(transport, id, {
      notify: ({ tone, title, message }) => {
        notifications[tone](title, message)
      },
      // A storage failure rejects (the executor catches it), as the controller expects.
      selection: {
        load: () =>
          new Promise<string | null>((resolve) => {
            resolve(readStored(key))
          }),
        save: (path) =>
          new Promise<void>((resolve) => {
            writeStored(key, path)
            resolve()
          }),
      },
    })
    holder.unsubscribe = bound.subscribe(() => {
      snapshot.value = bound.getSnapshot()
    })
    holder.controller = bound
    workspaceId.value = id
    return bound
  }

  /** Stop polling and drop all state (workspace switch, tools hidden). */
  function reset(): void {
    holder.unsubscribe?.()
    holder.controller?.dispose()
    holder.unsubscribe = null
    holder.controller = null
    workspaceId.value = null
    snapshot.value = INITIAL_GIT_SNAPSHOT
    onUnbind()
  }

  /**
   * Bind the store to a workspace and load/poll only while the panel is
   * visible. Switching workspaces starts from an empty snapshot.
   */
  function bind(id: string, visible: boolean): void {
    let bound = holder.controller
    if (bound?.workspaceId !== id) {
      reset()
      bound = connect(id)
    }
    bound.setVisible(visible)
  }

  return { controller: () => holder.controller, bind, reset }
}

/** Selections derived from the snapshot for the selected repository. */
function createSnapshotGetters(snapshot: ShallowRef<GitSnapshot>) {
  const field = <K extends keyof GitSnapshot>(key: K) => computed(() => snapshot.value[key])
  const busyOperation = field('busyOperation')
  const currentRepo = computed<GitRepo | null>(() => selectedGitRepo(snapshot.value))

  /** Local + remote ref badges per commit hash, grouped like vscode-git-graph. */
  const refGroupsByHash = computed(() => {
    const map = new Map<string, GitRefGroup[]>()
    const repo = currentRepo.value
    if (!repo) return map
    for (const [hash, tags] of gitRefTagsByHash(repo)) {
      map.set(hash, groupRefTags(tags, repo.remotes))
    }
    return map
  })

  return {
    repos: field('repos'),
    repoDetails: field('repoDetails'),
    detailsLoading: field('detailsLoading'),
    selectedRepoId: field('selectedRepoId'),
    loading: field('loading'),
    error: field('error'),
    busyOperation,
    lastConflict: field('lastConflict'),
    generatingCommitMessage: field('generatingCommitMessage'),
    historyLoading: field('historyLoading'),
    expandedCommitHash: field('expandedCommitHash'),
    currentRepo,
    currentBranch: computed(() => currentGitBranch(currentRepo.value)),
    /** Primary remote action: publish > sync > push > pull, none when idle. */
    suggestedRemoteAction: computed(() =>
      suggestRemoteAction(currentRepo.value, busyOperation.value !== null),
    ),
    /** Staged changes; conflicted (`U`) rows are never committable. */
    stagedChanges: computed(() => stagedGitChanges(currentRepo.value)),
    /** Unstaged changes; a path with both sides also appears in `stagedChanges`. */
    unstagedChanges: computed(() => unstagedGitChanges(currentRepo.value)),
    /** Unstaged paths that stage/discard all may touch (conflicts excluded). */
    bulkUnstagedPaths: computed(() => bulkUnstagedGitPaths(currentRepo.value)),
    refGroupsFor: (hash: string): GitRefGroup[] => refGroupsByHash.value.get(hash) ?? [],
  }
}

type SnapshotGetters = ReturnType<typeof createSnapshotGetters>

/** Commit details of the expanded commit, by the selected repository's key. */
function createCommitDetails(snapshot: ShallowRef<GitSnapshot>, getters: SnapshotGetters) {
  function commitKey(hash: string): string | null {
    const repo = getters.currentRepo.value
    return repo ? commitDetailsKey(repo.path, hash) : null
  }

  const expandedCommitDetails = computed<GitCommitDetails | null>(() => {
    const hash = getters.expandedCommitHash.value
    const key = hash && commitKey(hash)
    return key ? (snapshot.value.commitDetails[key] ?? null) : null
  })

  function isCommitDetailsLoading(hash: string): boolean {
    const key = commitKey(hash)
    return key !== null && snapshot.value.commitDetailsLoading[key] === true
  }

  function commitDetailsErrorFor(hash: string): string | null {
    const key = commitKey(hash)
    // gitErrorMessage never stores an empty message.
    return key ? (snapshot.value.commitDetailsError[key] ?? null) : null
  }

  return { expandedCommitDetails, isCommitDetailsLoading, commitDetailsErrorFor }
}

/** The working-tree side to show after a fresh snapshot, or null to close the diff. */
function keptDiffSide(
  repo: GitRepo,
  path: string,
  staged: boolean | null,
): { close: true } | { close: false; staged: boolean | null } {
  const row = repo.changes.find((change) => change.path === path)
  if (!row) return { close: true }
  if (staged === true && row.stagedKind === null) {
    return { close: false, staged: row.unstaged !== null ? false : null }
  }
  if (staged === false && row.unstaged === null) {
    return { close: false, staged: row.stagedKind !== null ? true : null }
  }
  return { close: false, staged }
}

/** The working-tree diff and commit file open in the editor (mutually exclusive). */
function createDiffSelection(
  workspaceId: Ref<string | null>,
  getters: SnapshotGetters,
  expandedCommitDetails: Ref<GitCommitDetails | null>,
) {
  /** Path of the working-tree change whose diff is open, if any. */
  const viewingDiffPath = ref<string | null>(null)
  /** Selected diff side: true = staged, false = unstaged, null = closed. */
  const viewingDiffStaged = ref<boolean | null>(null)
  /** newPath (or oldPath) of the commit file selected for diff, if any. */
  const expandedFilePath = ref<string | null>(null)

  /** Commit diff selection for the editor (hash + file), if any. */
  const viewingCommitDiff = computed<{ hash: string; file: GitCommitFile } | null>(() => {
    const details = expandedCommitDetails.value
    const path = expandedFilePath.value
    const file = path
      ? details?.fileChanges.find((f) => f.newPath === path || f.oldPath === path)
      : undefined
    return details && file ? { hash: details.hash, file } : null
  })

  function closeDiff(): void {
    viewingDiffPath.value = null
    viewingDiffStaged.value = null
  }

  // A different repository closes diff and commit-file selections.
  watch(
    getters.selectedRepoId,
    () => {
      closeDiff()
      expandedFilePath.value = null
    },
    { flush: 'sync' },
  )

  // Fresh snapshots keep the working-diff selection on an existing side.
  watch(
    getters.currentRepo,
    (repo) => {
      const path = viewingDiffPath.value
      if (!repo || !path) return
      const kept = keptDiffSide(repo, path, viewingDiffStaged.value)
      if (kept.close) closeDiff()
      else viewingDiffStaged.value = kept.staged
    },
    { flush: 'sync' },
  )

  /** Open the selected working-tree side in the workspace editor. */
  async function openDiff(path: string, staged: boolean): Promise<void> {
    // Working-tree and commit diffs are mutually exclusive.
    expandedFilePath.value = null
    viewingDiffPath.value = path
    viewingDiffStaged.value = staged
    const repo = getters.currentRepo.value
    if (!workspaceId.value || !repo) return
    await useEditorStore().openDiff({
      workspaceId: workspaceId.value,
      repoPath: repo.path,
      path,
      staged,
      oldPath: repo.changes.find((change) => change.path === path)?.oldPath ?? path,
    })
  }

  function selectCommitFile(path: string | null): void {
    closeDiff()
    expandedFilePath.value = path
    const selected = viewingCommitDiff.value
    const repo = getters.currentRepo.value
    if (!selected || !path || !workspaceId.value || !repo) return
    void useEditorStore().openCommitDiff({
      workspaceId: workspaceId.value,
      repoPath: repo.path,
      path,
      commitHash: selected.hash,
      oldPath: selected.file.oldPath,
    })
  }

  return {
    viewingDiffPath,
    viewingDiffStaged,
    expandedFilePath,
    viewingCommitDiff,
    openDiff,
    closeDiff,
    selectCommitFile,
  }
}

/** Commit details view height in px, persisted. */
function createDetailsHeight() {
  const cdvHeight = ref<number>(loadCdvHeight())

  function setCdvHeight(height: number): void {
    cdvHeight.value = Math.min(CDV_HEIGHT_MAX, Math.max(CDV_HEIGHT_MIN, height))
    try {
      writeStored(STORED.commitDetailsHeight, String(cdvHeight.value))
    } catch {
      // Storage may be unavailable (private mode); the height still applies.
    }
  }

  return { cdvHeight, setCdvHeight }
}

type Mutation = <A extends unknown[]>(
  run: (bound: GitController, ...args: A) => Promise<boolean>,
) => (...args: A) => Promise<boolean>

/** The controller's serialized mutations as store actions. */
function controllerMutations(mutation: Mutation) {
  return {
    stage: mutation((c, path: string) => c.stage(path)),
    unstage: mutation((c, path: string) => c.unstage(path)),
    stageAll: mutation((c) => c.stageAll()),
    unstageAll: mutation((c) => c.unstageAll()),
    discard: mutation((c, path: string) => c.discard(path)),
    discardAll: mutation((c, paths: string[]) => c.discardAll(paths)),
    commit: mutation((c, message: string, andPush?: boolean) => c.commit(message, andPush)),
    push: mutation((c) => c.push()),
    fetchRemote: mutation((c) => c.fetchRemote()),
    pull: mutation((c) => c.pull()),
    sync: mutation((c) => c.sync()),
    checkoutBranch: mutation((c, name: string) => c.checkoutBranch(name)),
    checkoutCommit: mutation((c, hash: string) => c.checkoutCommit(hash)),
    checkoutRemoteBranch: mutation((c, remoteRef: string, localName?: string) =>
      c.checkoutRemoteBranch(remoteRef, localName),
    ),
    createBranch: mutation((c, name: string, fromHash: string, checkout: boolean) =>
      c.createBranch(name, fromHash, checkout),
    ),
    renameBranch: mutation((c, oldName: string, newName: string) =>
      c.renameBranch(oldName, newName),
    ),
    deleteBranch: mutation((c, name: string) => c.deleteBranch(name)),
    mergeIntoCurrent: mutation((c, branch: string) => c.mergeIntoCurrent(branch)),
    mergeCurrentInto: mutation((c, target: string) => c.mergeCurrentInto(target)),
    mergeAbort: mutation((c) => c.mergeAbort()),
    applyStash: mutation((c, selector: string) => c.applyStash(selector)),
    popStash: mutation((c, selector: string) => c.popStash(selector)),
    dropStash: mutation((c, selector: string) => c.dropStash(selector)),
    createBranchFromStash: mutation((c, selector: string, branch: string) =>
      c.createBranchFromStash(selector, branch),
    ),
  }
}

export const useGitStore = defineStore('git', () => {
  const snapshot = shallowRef<GitSnapshot>(INITIAL_GIT_SNAPSHOT)
  const workspaceId = ref<string | null>(null)
  const getters = createSnapshotGetters(snapshot)
  const details = createCommitDetails(snapshot, getters)
  const diffs = createDiffSelection(workspaceId, getters, details.expandedCommitDetails)
  const binding = createBinding({ snapshot, workspaceId }, () => {
    diffs.closeDiff()
    diffs.expandedFilePath.value = null
  })
  const { controller } = binding

  /** Store action (seen by `$onAction`) delegating to the bound controller. */
  const mutation: Mutation =
    (run) =>
    (...args) => {
      const bound = controller()
      return bound ? run(bound, ...args) : Promise.resolve(false)
    }

  return {
    workspaceId,
    ...getters,
    ...details,
    ...diffs,
    ...createDetailsHeight(),
    bind: binding.bind,
    reset: binding.reset,
    refresh: (options?: { silent?: boolean; withDetails?: boolean; force?: boolean }) =>
      controller()?.refresh(options) ?? Promise.resolve(false),
    fetchAndRefresh: () => controller()?.fetchAndRefresh() ?? Promise.resolve(),
    loadMoreHistory: (branch?: string) =>
      controller()?.loadMoreHistory(branch) ?? Promise.resolve(),
    generateCommitMessage: () => controller()?.generateCommitMessage() ?? Promise.resolve(null),
    selectRepo: (id: string) => controller()?.selectRepo(id),
    toggleCommitDetails: async (hash: string): Promise<void> => {
      // Switching or closing commits clears the selected file.
      diffs.expandedFilePath.value = null
      await controller()?.toggleCommitDetails(hash)
    },
    closeCommitDetails: (): void => {
      diffs.expandedFilePath.value = null
      controller()?.closeCommitDetails()
    },
    ...controllerMutations(mutation),
  }
})
