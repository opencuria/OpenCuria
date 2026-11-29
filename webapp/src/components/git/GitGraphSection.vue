<script setup lang="ts">
/**
 * Git graph section: commit history with lanes; expanding a commit lazy-loads its details.
 *
 * Stash entries render like vscode-git-graph: exactly one synthetic
 * single-parent row per stash, spliced directly above its base commit
 * (ring node + `stash@{n}` badge, stash context menu). The internal
 * `index on …` / `untracked files on …` commits never reach the backend
 * history, so they cannot appear as rows.
 *
 * Header offers a branch filter and a create-branch action (disabled for
 * unborn repos without a base commit). Local branch tags open a dropdown
 * with checkout / rename / delete / merge actions; remote refs open a
 * dropdown with checkout / copy actions. Rows and graph nodes are
 * window-virtualized (overscan ~20); an IntersectionObserver sentinel
 * paginates history when `hasMore` (the "Load more" button stays as
 * fallback for environments without IntersectionObserver).
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import type { CSSProperties } from 'vue'
import type { GitRefGroup } from '@opencuria/chat-core/gitRefGroups'
import { gitBranchColor } from '@/lib/gitGraph'
import {
  GIT_GRAPH_GRID_Y,
  GIT_GRAPH_NODE_R,
  branchPath,
  computeGitGraphLayout,
  filterReachableCommits,
  vertexPixel,
} from '@opencuria/chat-core/gitGraph'
import { insertStashCommits } from '@opencuria/chat-core/gitStash'
import { useGitStore } from '@/stores/git'
import { formatRelativeTime } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ContextMenu, ContextMenuTrigger } from '@/components/ui/context-menu'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Archive, Check, ChevronDown, GitBranch, GitBranchPlus, Loader2 } from '@lucide/vue'
import { findScrollViewport, useGitGraphWindow } from '@/composables/useGitGraphWindow'
import GitBranchDialog from './GitBranchDialog.vue'
import GitCommitDetailsView from './GitCommitDetailsView.vue'
import GitCommitMenu from './GitCommitMenu.vue'
import GitDeleteBranchDialog from './GitDeleteBranchDialog.vue'
import GitDropStashDialog from './GitDropStashDialog.vue'
import GitMergeDialog from './GitMergeDialog.vue'
import GitRefGroupBadge from './GitRefGroupBadge.vue'

const store = useGitStore()

/** Fixed table header height in px; the graph SVG starts below it. */
const HEADER_HEIGHT = 29
const DATE_COL_WIDTH = 72
const NUM_COLUMNS = 3

/** Branch filter: null shows all branches. */
const filterBranch = ref<string | null>(null)

const activeFilter = computed(() => {
  const branches = store.currentRepo?.branches ?? []
  return branches.some((b) => b.name === filterBranch.value) ? filterBranch.value : null
})

const repo = computed(() => store.currentRepo)

/** Commits in display order (honours the branch filter, then stash splice). */
const commits = computed(() => {
  const current = repo.value
  if (!current) return []
  let base = current.commits
  if (activeFilter.value) {
    const branch = current.branches.find((b) => b.name === activeFilter.value)
    if (branch) {
      base = filterReachableCommits(current.commits, branch.tipHash)
    }
  }
  // One synthetic row per stash directly above its base commit (stashes
  // whose base is filtered out or not yet loaded are skipped).
  return insertStashCommits(base, current.stashes ?? [])
})

const headHash = computed(() => repo.value?.headHash ?? null)
const expandY = computed(() => store.cdvHeight)
const expandedIndex = computed(() => {
  if (!store.expandedCommitHash) return -1
  return commits.value.findIndex((c) => c.hash === store.expandedCommitHash)
})

const layout = computed(() =>
  computeGitGraphLayout(commits.value, {
    headHash: headHash.value,
    expandedIndex: expandedIndex.value,
    expandY: expandY.value,
  }),
)

const renderedBranches = computed(() =>
  layout.value.branches.map((branch) => ({
    colour: branch.colour,
    d: branchPath(branch, expandedIndex.value, expandY.value),
  })),
)

const renderedNodes = computed(() =>
  layout.value.vertices.map((vertex) => {
    const pixel = vertexPixel(vertex, expandedIndex.value, expandY.value)
    return { ...vertex, cx: pixel.cx, cy: pixel.cy }
  }),
)

const vertexColours = computed(() => layout.value.vertexColours)

const graphColWidth = computed(() => layout.value.contentWidth)
const graphSvgWidth = computed(() => layout.value.contentWidth)
const graphSvgHeight = computed(() => layout.value.height)

const isDetached = computed(() => repo.value?.currentBranch === null)
/** No commits yet (unborn repo): there is no base commit to branch from. */
const isUnborn = computed(
  () => (repo.value?.commits.length ?? 0) === 0 || repo.value?.headHash === null,
)
const isBusy = computed(() => store.busyOperation !== null)
const hoveredHash = ref<string | null>(null)

function isHead(hash: string): boolean {
  return repo.value?.headHash === hash
}

/** True when the row at `hash` is a synthetic stash node. */
function nodeIsStash(hash: string): boolean {
  return commits.value.some((c) => c.hash === hash && c.stash != null)
}

/** Selector for a synthetic stash node hash (null for real commits). */
function stashSelectorForHash(hash: string): string | null {
  return commits.value.find((c) => c.hash === hash)?.stash?.selector ?? null
}

/** Short label for a stash badge (drops the `stash` prefix: `@{0}`). */
function stashBadgeLabel(selector: string): string {
  return selector.startsWith('stash') ? selector.slice('stash'.length) : selector
}

function isExpanded(hash: string): boolean {
  return store.expandedCommitHash === hash
}

function rowStyle(index: number): CSSProperties {
  return {
    '--git-graph-color': gitBranchColor(vertexColours.value[index] ?? 0),
  } as CSSProperties
}

function onRowClick(hash: string, event: MouseEvent): void {
  const target = event.target as HTMLElement | null
  if (target?.closest('button, a, input')) return
  void store.toggleCommitDetails(hash)
}

function onRowKeydown(hash: string, event: KeyboardEvent): void {
  if (event.key !== 'Enter' && event.key !== ' ') return
  event.preventDefault()
  void store.toggleCommitDetails(hash)
}

function onEscape(event: KeyboardEvent): void {
  if (event.key === 'Escape' && store.expandedCommitHash) {
    store.closeCommitDetails()
  }
}

/** Ref groups (one badge per local branch + its same-name remotes) for a commit. */
function groupsFor(hash: string): GitRefGroup[] {
  const groups = store.refGroupsFor(hash)
  if (isDetached.value && isHead(hash)) {
    return [
      { key: 'head:HEAD', local: { name: 'HEAD', current: true }, remotes: [], isHead: true },
      ...groups,
    ]
  }
  return groups
}

// --- Actions & dialogs ---

const branchDialogOpen = ref(false)
const branchDialogMode = ref<'create' | 'rename'>('create')
const branchDialogBranch = ref('')
const branchDialogFromHash = ref('')
/**
 * Non-empty while the create-branch dialog runs in "from stash" mode:
 * submit calls `createBranchFromStash(selector, name)` instead of the
 * regular `createBranch`. Cleared on close/submit.
 */
const stashBranchSelector = ref('')

function openCreateBranch(fromHash: string): void {
  branchDialogMode.value = 'create'
  branchDialogFromHash.value = fromHash
  branchDialogBranch.value = ''
  stashBranchSelector.value = ''
  branchDialogOpen.value = true
}

function openRenameBranch(name: string): void {
  branchDialogMode.value = 'rename'
  branchDialogBranch.value = name
  branchDialogOpen.value = true
}

const mergeDialogOpen = ref(false)
const mergeDirection = ref<'into-current' | 'current-into'>('into-current')
const mergeBranch = ref('')

function openMerge(direction: 'into-current' | 'current-into', branch: string): void {
  mergeDirection.value = direction
  mergeBranch.value = branch
  mergeDialogOpen.value = true
}

const deleteDialogOpen = ref(false)
const deleteBranchName = ref('')

function openDeleteBranch(name: string): void {
  // The current branch can never be deleted (backend would reject).
  if (name === store.currentRepo?.currentBranch) return
  deleteBranchName.value = name
  deleteDialogOpen.value = true
}

// --- Stash actions & dialogs -------------------------------------------------

const dropStashDialogOpen = ref(false)
const dropStashSelector = ref('')

function openDropStash(selector: string): void {
  dropStashSelector.value = selector
  dropStashDialogOpen.value = true
}

function openCreateBranchFromStash(selector: string): void {
  // Reuse the create-branch dialog; the submit path detects stash mode
  // via `stashSelector` and calls createBranchFromStash instead.
  stashBranchSelector.value = selector
  branchDialogMode.value = 'create'
  branchDialogFromHash.value = ''
  branchDialogBranch.value = ''
  branchDialogOpen.value = true
}

async function loadMore(): Promise<void> {
  if (store.historyLoading || store.busyOperation !== null) return
  await store.loadMoreHistory(activeFilter.value ?? undefined)
}

const sectionRoot = ref<HTMLElement | null>(null)
const {
  scrollHost,
  readScrollMetrics,
  attachScrollTracking,
  detachScrollTracking,
  topSpacerHeight,
  bottomSpacerHeight,
  visibleRows,
  visibleBranches,
  visibleNodes,
} = useGitGraphWindow({
  commits,
  expandedIndex,
  expandY,
  vertexColours,
  renderedBranches,
  renderedNodes,
  root: sectionRoot,
  headerHeight: HEADER_HEIGHT,
})

// --- Infinite scroll -----------------------------------------------------------

const sentinel = ref<HTMLElement | null>(null)
let sentinelObserver: IntersectionObserver | null = null
/** In-flight guard: store.historyLoading flips async, so guard locally too. */
let loadMoreInFlight = false

async function maybeLoadMore(): Promise<void> {
  const repo = store.currentRepo
  if (!repo?.hasMore || store.historyLoading || store.busyOperation !== null) return
  if (loadMoreInFlight) return
  loadMoreInFlight = true
  try {
    await store.loadMoreHistory(activeFilter.value ?? undefined)
  } finally {
    loadMoreInFlight = false
  }
}

function setupSentinelObserver(): void {
  teardownSentinelObserver()
  const target = sentinel.value
  if (!target || typeof IntersectionObserver === 'undefined') return
  const root = scrollHost.value ?? findScrollViewport(sectionRoot.value)
  sentinelObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) void maybeLoadMore()
      }
    },
    { root: root ?? null, rootMargin: '200px' },
  )
  sentinelObserver.observe(target)
}

function teardownSentinelObserver(): void {
  sentinelObserver?.disconnect()
  sentinelObserver = null
}

onMounted(() => {
  window.addEventListener('keydown', onEscape)
  attachScrollTracking()
  setupSentinelObserver()
})

onUnmounted(() => {
  window.removeEventListener('keydown', onEscape)
  detachScrollTracking()
  teardownSentinelObserver()
})

// Re-attach tracking + observer once the ScrollArea viewport exists, and
// re-observe the sentinel whenever it (re-)renders (e.g. toggled by hasMore).
watch(
  [sectionRoot, sentinel, () => store.currentRepo?.hasMore],
  () => {
    attachScrollTracking()
    setupSentinelObserver()
  },
  { flush: 'post' },
)

// Window size changes don't fire viewport scroll events — poll metrics.
watch(
  () => commits.value.length,
  () => readScrollMetrics(),
)
</script>

<template>
  <div ref="sectionRoot" class="flex h-full flex-col" data-testid="git-graph-section">
    <div class="flex shrink-0 items-center gap-1 border-b border-border px-2 py-1">
      <DropdownMenu>
        <DropdownMenuTrigger as-child>
          <Button
            variant="ghost"
            size="sm"
            class="h-6 min-w-0 gap-1.5 px-1.5 text-xs"
            data-testid="git-graph-filter"
          >
            <GitBranch :size="12" class="shrink-0" />
            <span class="truncate">{{ activeFilter ?? 'All branches' }}</span>
            <ChevronDown :size="11" class="shrink-0 text-muted-foreground" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          <DropdownMenuItem data-testid="git-graph-filter-all" @click="filterBranch = null">
            <Check :size="13" :class="{ invisible: activeFilter !== null }" />
            All branches
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            v-for="branch in store.currentRepo?.branches ?? []"
            :key="branch.name"
            :data-testid="`git-graph-filter-branch-${branch.name}`"
            @click="filterBranch = branch.name"
          >
            <Check :size="13" :class="{ invisible: activeFilter !== branch.name }" />
            {{ branch.name }}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <span class="flex-1" />
      <TooltipProvider>
        <Tooltip>
          <TooltipTrigger as-child>
            <span class="inline-flex">
              <Button
                variant="ghost"
                size="icon-sm"
                class="h-6 w-6"
                :disabled="isUnborn"
                title="Create branch"
                data-testid="git-create-branch"
                @click="openCreateBranch(store.currentRepo?.headHash ?? '')"
              >
                <GitBranchPlus :size="13" />
              </Button>
            </span>
          </TooltipTrigger>
          <TooltipContent v-if="isUnborn" side="bottom">
            No commits yet — no base commit to branch from
          </TooltipContent>
        </Tooltip>
      </TooltipProvider>
    </div>

    <ScrollArea class="min-h-0 flex-1">
      <div v-if="commits.length > 0" class="relative">
        <svg
          :width="graphSvgWidth"
          :height="graphSvgHeight"
          class="pointer-events-none absolute left-0 top-0 z-[2]"
          :style="{ top: `${HEADER_HEIGHT}px` }"
          aria-hidden="true"
          data-testid="git-graph-svg"
        >
          <template v-for="path in visibleBranches" :key="path.key">
            <path
              :d="path.d"
              stroke="var(--card)"
              stroke-opacity="0.75"
              stroke-width="4"
              fill="none"
            />
            <path :d="path.d" :stroke="gitBranchColor(path.colour)" stroke-width="2" fill="none" />
          </template>
          <circle
            v-for="node in visibleNodes"
            :key="`node-${node.hash}`"
            :cx="node.cx"
            :cy="node.cy"
            :r="hoveredHash === node.hash ? GIT_GRAPH_NODE_R + 1 : GIT_GRAPH_NODE_R"
            :fill="
              nodeIsStash(node.hash)
                ? 'var(--card)'
                : node.isCurrent
                  ? 'var(--card)'
                  : gitBranchColor(node.colour)
            "
            :stroke="gitBranchColor(node.colour)"
            :stroke-opacity="node.isCurrent || nodeIsStash(node.hash) ? undefined : 0.75"
            :stroke-width="node.isCurrent || nodeIsStash(node.hash) ? 2 : 1"
            class="pointer-events-auto cursor-pointer"
            :data-testid="`git-graph-node-${node.hash}`"
            :data-stash="nodeIsStash(node.hash) ? stashSelectorForHash(node.hash) : undefined"
            @mouseenter="hoveredHash = node.hash"
            @mouseleave="hoveredHash = null"
            @click.stop="void store.toggleCommitDetails(node.hash)"
          />
        </svg>

        <table class="w-full table-fixed border-collapse">
          <colgroup>
            <col :style="{ width: `${graphColWidth}px` }" />
            <col />
            <col :style="{ width: `${DATE_COL_WIDTH}px` }" />
          </colgroup>
          <thead class="sticky top-0 z-[3] bg-card">
            <tr :style="{ height: `${HEADER_HEIGHT - 1}px` }">
              <th
                class="border-b border-border px-3 text-left text-xs font-medium text-muted-foreground"
                data-testid="git-graph-header-graph"
              >
                Graph
              </th>
              <th
                class="border-b border-border px-1 text-left text-xs font-medium text-muted-foreground"
                data-testid="git-graph-header-description"
              >
                Description
              </th>
              <th
                class="border-b border-border px-1 text-left text-xs font-medium text-muted-foreground"
                data-testid="git-graph-header-date"
              >
                Date
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="topSpacerHeight > 0" data-testid="git-graph-spacer-top" aria-hidden="true">
              <td :colspan="NUM_COLUMNS" :style="{ height: `${topSpacerHeight}px`, padding: 0 }" />
            </tr>
            <template v-for="{ commit, index, colour } in visibleRows" :key="commit.hash">
              <ContextMenu>
                <ContextMenuTrigger as-child>
                  <tr
                    class="cursor-pointer hover:bg-muted"
                    :class="{ 'bg-muted': isExpanded(commit.hash) }"
                    :style="[{ height: `${GIT_GRAPH_GRID_Y}px` }, rowStyle(index)]"
                    :data-color="vertexColours[index]"
                    :data-testid="'git-graph-row'"
                    :data-hash="commit.hash"
                    tabindex="0"
                    @click="onRowClick(commit.hash, $event)"
                    @keydown="onRowKeydown(commit.hash, $event)"
                  >
                    <td />
                    <td class="max-w-0 px-1">
                      <span class="flex min-w-0 items-center gap-1 leading-6">
                        <span
                          v-if="commit.stash"
                          class="inline-flex h-[18px] shrink-0 items-center gap-0.5 overflow-hidden rounded-[5px] border border-dashed px-1 text-[11px] leading-[16px] text-muted-foreground"
                          :title="commit.stash.selector"
                          :data-testid="`git-stash-tag-${commit.stash.selector}`"
                        >
                          <Archive :size="10" class="shrink-0" />
                          <span class="truncate">{{ stashBadgeLabel(commit.stash.selector) }}</span>
                        </span>
                        <GitRefGroupBadge
                          v-for="group in groupsFor(commit.hash)"
                          :key="group.key"
                          :group="group"
                          :colour="colour"
                          :busy="isBusy"
                          :detached="isDetached"
                          @rename="openRenameBranch"
                          @delete="openDeleteBranch"
                          @merge="openMerge"
                        />
                        <span
                          class="block min-w-0 flex-1 truncate text-xs text-foreground"
                          :class="{ 'font-medium': isHead(commit.hash) }"
                          :title="commit.message"
                        >
                          {{ commit.message }}
                        </span>
                      </span>
                    </td>
                    <td
                      class="max-w-0 whitespace-nowrap px-1 text-xs text-muted-foreground"
                      :title="commit.timestamp"
                    >
                      <span class="block truncate leading-6">
                        {{ formatRelativeTime(commit.timestamp) }}
                      </span>
                    </td>
                  </tr>
                </ContextMenuTrigger>
                <GitCommitMenu
                  :commit="commit"
                  :unborn="isUnborn"
                  @create-branch="openCreateBranch"
                  @create-branch-from-stash="openCreateBranchFromStash"
                  @drop-stash="openDropStash"
                />
              </ContextMenu>
              <tr
                v-if="isExpanded(commit.hash)"
                :key="`${commit.hash}-details`"
                data-testid="git-commit-details-row"
              >
                <td
                  :colspan="NUM_COLUMNS"
                  class="border-y border-border bg-muted/30 p-0"
                  :style="{ paddingLeft: `${graphColWidth}px` }"
                >
                  <GitCommitDetailsView :hash="commit.hash" />
                </td>
              </tr>
            </template>
            <tr
              v-if="bottomSpacerHeight > 0"
              data-testid="git-graph-spacer-bottom"
              aria-hidden="true"
            >
              <td
                :colspan="NUM_COLUMNS"
                :style="{ height: `${bottomSpacerHeight}px`, padding: 0 }"
              />
            </tr>
          </tbody>
        </table>
        <div v-if="store.currentRepo?.hasMore" class="flex justify-center px-2 py-2">
          <div
            ref="sentinel"
            data-testid="git-history-sentinel"
            class="h-px w-full"
            aria-hidden="true"
          />
          <Button
            variant="outline"
            size="sm"
            class="h-7 text-xs"
            :disabled="store.historyLoading || isBusy"
            data-testid="git-load-more"
            @click="void loadMore()"
          >
            <Loader2 v-if="store.historyLoading" :size="12" class="animate-spin" />
            {{ store.historyLoading ? 'Loading…' : 'Load more' }}
          </Button>
        </div>
      </div>
      <p
        v-else
        class="px-3 py-4 text-center text-xs text-muted-foreground"
        data-testid="git-graph-empty"
      >
        {{
          isUnborn ? 'No commits yet — commit something to start the history' : 'No commits to show'
        }}
      </p>
    </ScrollArea>

    <GitBranchDialog
      v-model:open="branchDialogOpen"
      :mode="branchDialogMode"
      :branch-name="branchDialogBranch"
      :from-hash="branchDialogFromHash"
      :stash-selector="stashBranchSelector"
      @update:open="
        (v) => {
          if (!v) stashBranchSelector = ''
        }
      "
    />
    <GitDropStashDialog v-model:open="dropStashDialogOpen" :selector="dropStashSelector" />
    <GitDeleteBranchDialog v-model:open="deleteDialogOpen" :branch="deleteBranchName" />
    <GitMergeDialog
      v-model:open="mergeDialogOpen"
      :direction="mergeDirection"
      :branch="mergeBranch"
    />
  </div>
</template>
