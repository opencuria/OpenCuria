<script setup lang="ts">
/**
 * One commit of the git graph: the table row (stash badge, ref badges,
 * message, date) with its context menu, and the inline details row below
 * the expanded commit. A click or Enter/Space toggles the details.
 */
import { computed } from 'vue'
import type { CSSProperties } from 'vue'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'
import type { GitRefGroup } from '@opencuria/chat-core/gitRefGroups'
import { GIT_GRAPH_GRID_Y } from '@opencuria/chat-core/gitGraph'
import { gitBranchColor } from '@/lib/gitGraph'
import { formatRelativeTime } from '@/lib/utils'
import { useGitStore } from '@/stores/git'
import { ContextMenu, ContextMenuTrigger } from '@/components/ui/context-menu'
import { Archive } from '@lucide/vue'
import GitCommitDetailsView from './GitCommitDetailsView.vue'
import GitCommitMenu from './GitCommitMenu.vue'
import GitRefGroupBadge from './GitRefGroupBadge.vue'

const props = defineProps<{
  commit: GitCommit
  /** Lane colour of the commit. */
  colour: number
  /** Colour index of the commit's graph vertex. */
  vertexColour: number | undefined
  /** No commits yet: there is no base to branch from. */
  unborn: boolean
  /** Width of the graph column; the details start after it. */
  graphWidth: number
  /** Number of table columns the details row spans. */
  columns: number
}>()

const emit = defineEmits<{
  rename: [name: string]
  delete: [name: string]
  merge: [direction: 'into-current' | 'current-into', name: string]
  'create-branch': [hash: string]
  'create-branch-from-stash': [selector: string]
  'drop-stash': [selector: string]
}>()

const store = useGitStore()

const expanded = computed(() => store.expandedCommitHash === props.commit.hash)
const isHead = computed(() => store.currentRepo?.headHash === props.commit.hash)
const isDetached = computed(() => store.currentRepo?.currentBranch === null)
const isBusy = computed(() => store.busyOperation !== null)

const rowStyle = computed<CSSProperties[]>(() => [
  { height: `${String(GIT_GRAPH_GRID_Y)}px` },
  { '--git-graph-color': gitBranchColor(props.vertexColour ?? 0) },
])

/** Ref badges (one per local branch with its same-name remotes); detached HEAD first. */
const groups = computed<GitRefGroup[]>(() => {
  const refGroups = store.refGroupsFor(props.commit.hash)
  if (!isDetached.value || !isHead.value) return refGroups
  return [
    { key: 'head:HEAD', local: { name: 'HEAD', current: true }, remotes: [], isHead: true },
    ...refGroups,
  ]
})

/** Short label for a stash badge (drops the `stash` prefix: `@{0}`). */
function stashBadgeLabel(selector: string): string {
  return selector.startsWith('stash') ? selector.slice('stash'.length) : selector
}

function onRowClick(event: MouseEvent): void {
  if (event.target instanceof Element && event.target.closest('button, a, input')) return
  void store.toggleCommitDetails(props.commit.hash)
}

function onRowKeydown(event: KeyboardEvent): void {
  if (event.key !== 'Enter' && event.key !== ' ') return
  event.preventDefault()
  void store.toggleCommitDetails(props.commit.hash)
}
</script>

<template>
  <ContextMenu>
    <ContextMenuTrigger as-child>
      <tr
        class="cursor-pointer hover:bg-muted"
        :class="{ 'bg-muted': expanded }"
        :style="rowStyle"
        :data-color="vertexColour"
        data-testid="git-graph-row"
        :data-hash="commit.hash"
        tabindex="0"
        @click="onRowClick"
        @keydown="onRowKeydown"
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
              v-for="group in groups"
              :key="group.key"
              :group="group"
              :colour="colour"
              :busy="isBusy"
              :detached="isDetached"
              @rename="(name) => emit('rename', name)"
              @delete="(name) => emit('delete', name)"
              @merge="(direction, name) => emit('merge', direction, name)"
            />
            <span
              class="block min-w-0 flex-1 truncate text-xs text-foreground"
              :class="{ 'font-medium': isHead }"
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
      :unborn="unborn"
      @create-branch="(hash) => emit('create-branch', hash)"
      @create-branch-from-stash="(selector) => emit('create-branch-from-stash', selector)"
      @drop-stash="(selector) => emit('drop-stash', selector)"
    />
  </ContextMenu>
  <tr v-if="expanded" data-testid="git-commit-details-row">
    <td
      :colspan="columns"
      class="border-y border-border bg-muted/30 p-0"
      :style="{ paddingLeft: `${graphWidth}px` }"
    >
      <GitCommitDetailsView :hash="commit.hash" />
    </td>
  </tr>
</template>
