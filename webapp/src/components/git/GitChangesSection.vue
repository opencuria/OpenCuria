<script setup lang="ts">
/**
 * GitChangesSection — VSCode-style source control section of the Git tab.
 *
 * The commit box (GitCommitBox) above collapsible "Staged Changes" and
 * "Changes" groups. A merge banner shows while a merge is in
 * progress (with an abort confirmation dialog). Group headers offer bulk
 * actions (unstage all; discard all, stage all) and file rows hover
 * actions (stage/unstage, discard) — discards always ask first. Clicking a
 * row opens the working diff in the main area (staged vs unstaged aware).
 * Both groups form one list of equally tall rows of which only the rows in
 * view are rendered, so thousands of changes stay cheap.
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { GitFileChange } from '@opencuria/chat-core/gitTypes'
import { useGitStore } from '@/stores/git'
import { useRowWindow } from '@/composables/useRowWindow'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { ScrollArea } from '@/components/ui/scroll-area'
import { AlertTriangle, ChevronDown, Minus, Plus, Undo2 } from '@lucide/vue'
import GitCommitBox from './GitCommitBox.vue'
import GitFileRow from './GitFileRow.vue'

const store = useGitStore()

const isBusy = computed(() => store.busyOperation !== null)
const isMerging = computed(() => store.currentRepo?.mergeState.merging === true)
const conflictCount = computed(
  () => store.currentRepo?.changes.filter((c) => c.conflict !== null).length ?? 0,
)

// --- Merge abort confirmation ---

const abortDialogOpen = ref(false)
const abortSubmitting = ref(false)

function openAbortDialog(): void {
  abortDialogOpen.value = true
}

async function confirmAbort(): Promise<void> {
  if (abortSubmitting.value) return
  abortSubmitting.value = true
  try {
    const ok = await store.mergeAbort()
    if (ok) abortDialogOpen.value = false
  } finally {
    abortSubmitting.value = false
  }
}

// --- Discard confirmation (one file or all changes) ---

/** Paths awaiting confirmation; pinned so later polls can't widen the set. */
const discardTargets = ref<string[] | null>(null)
const discardingAll = ref(false)

const untrackedDiscardCount = computed(() => {
  const targets = new Set(discardTargets.value ?? [])
  return store.unstagedChanges.filter((c) => targets.has(c.path) && c.unstaged === 'untracked')
    .length
})

function askDiscard(path: string): void {
  discardingAll.value = false
  discardTargets.value = [path]
}

function askDiscardAll(): void {
  if (store.bulkUnstagedPaths.length === 0) return
  discardingAll.value = true
  discardTargets.value = [...store.bulkUnstagedPaths]
}

function confirmDiscard(): void {
  const targets = discardTargets.value ?? []
  if (discardingAll.value) void store.discardAll(targets)
  else if (targets[0]) void store.discard(targets[0])
  discardTargets.value = null
}

const stagedOpen = ref(true)
const changesOpen = ref(true)

// --- Rows (headers, files, empty notes) rendered in a window ---

/** Height of every row in px (`h-6`). */
const ROW_HEIGHT = 24
/** The list's top padding (`p-1`). */
const LIST_PADDING = 4

type ChangeGroup = 'staged' | 'changes'
type ChangeRow =
  | { key: string; kind: 'header'; group: ChangeGroup }
  | { key: string; kind: 'empty'; group: ChangeGroup }
  | { key: string; kind: 'file'; group: ChangeGroup; change: GitFileChange }

function groupRows(group: ChangeGroup, open: boolean, changes: GitFileChange[]): ChangeRow[] {
  const header: ChangeRow = { key: `${group}-header`, kind: 'header', group }
  if (!open) return [header]
  if (changes.length === 0) return [header, { key: `${group}-empty`, kind: 'empty', group }]
  return [
    header,
    ...changes.map(
      (change): ChangeRow => ({ key: `${group}:${change.path}`, kind: 'file', group, change }),
    ),
  ]
}

const rows = computed(() => [
  ...groupRows('staged', stagedOpen.value, store.stagedChanges),
  ...groupRows('changes', changesOpen.value, store.unstagedChanges),
])

const sectionRoot = ref<HTMLElement | null>(null)
const rowWindow = useRowWindow({
  count: computed(() => rows.value.length),
  rowHeight: ROW_HEIGHT,
  root: sectionRoot,
  offset: LIST_PADDING,
})
const visibleRows = computed(() => {
  const { start, end } = rowWindow.range.value
  return rows.value.slice(start, end)
})

function toggleGroup(group: ChangeGroup): void {
  if (group === 'staged') stagedOpen.value = !stagedOpen.value
  else changesOpen.value = !changesOpen.value
}

onMounted(rowWindow.attachScrollTracking)
onUnmounted(rowWindow.detachScrollTracking)
</script>

<template>
  <div ref="sectionRoot" class="flex h-full flex-col" data-testid="git-changes-section">
    <GitCommitBox />

    <!-- Merge in progress banner -->
    <div
      v-if="isMerging"
      class="shrink-0 border-b border-warning/40 bg-warning/10 px-2 py-1.5"
      data-testid="git-merge-in-progress"
    >
      <div class="flex items-center gap-1.5">
        <AlertTriangle :size="13" class="shrink-0 text-warning" />
        <p class="min-w-0 flex-1 truncate text-xs font-medium text-foreground">
          Merge in progress
          <span class="font-normal text-muted-foreground">
            — resolve
            {{ conflictCount === 1 ? '1 conflict' : `${conflictCount} conflicts` }}
            then commit the result
          </span>
        </p>
        <Button
          variant="outline"
          size="sm"
          class="h-6 shrink-0 text-[11px]"
          data-testid="git-merge-abort"
          :disabled="isBusy"
          @click="openAbortDialog"
        >
          Abort merge
        </Button>
      </div>
    </div>

    <!-- Change groups -->
    <ScrollArea class="min-h-0 flex-1">
      <div class="p-1">
        <div :style="{ height: `${rowWindow.topSpacerHeight.value}px` }" aria-hidden="true" />
        <template v-for="row in visibleRows" :key="row.key">
          <div
            v-if="row.kind === 'header'"
            class="group/header flex h-6 items-center gap-1 rounded-md px-1"
          >
            <button
              type="button"
              class="flex min-w-0 flex-1 items-center gap-1 text-left text-xs font-medium text-foreground"
              :aria-expanded="row.group === 'staged' ? stagedOpen : changesOpen"
              :data-testid="row.group === 'staged' ? 'git-staged-trigger' : 'git-changes-trigger'"
              @click="toggleGroup(row.group)"
            >
              <ChevronDown
                :size="12"
                class="shrink-0 text-muted-foreground"
                :class="{
                  '-rotate-90': !(row.group === 'staged' ? stagedOpen : changesOpen),
                }"
              />
              {{ row.group === 'staged' ? 'Staged Changes' : 'Changes' }}
              <span class="text-muted-foreground">
                {{
                  row.group === 'staged' ? store.stagedChanges.length : store.unstagedChanges.length
                }}
              </span>
            </button>
            <template v-if="row.group === 'staged'">
              <Button
                v-if="store.stagedChanges.length > 0"
                variant="ghost"
                size="icon-sm"
                class="h-5 w-5 opacity-0 transition-opacity group-hover/header:opacity-100"
                title="Unstage All Changes"
                data-testid="git-unstage-all"
                @click="void store.unstageAll()"
              >
                <Minus :size="12" />
              </Button>
            </template>
            <template v-else>
              <Button
                v-if="store.bulkUnstagedPaths.length > 0"
                variant="ghost"
                size="icon-sm"
                class="h-5 w-5 opacity-0 transition-opacity group-hover/header:opacity-100"
                title="Discard All Changes"
                data-testid="git-discard-all"
                @click="askDiscardAll"
              >
                <Undo2 :size="12" />
              </Button>
              <Button
                v-if="store.unstagedChanges.length > 0"
                variant="ghost"
                size="icon-sm"
                class="h-5 w-5 opacity-0 transition-opacity group-hover/header:opacity-100"
                title="Stage All Changes"
                data-testid="git-stage-all"
                @click="void store.stageAll()"
              >
                <Plus :size="12" />
              </Button>
            </template>
          </div>
          <p
            v-else-if="row.kind === 'empty'"
            class="flex h-6 items-center px-2 text-[11px] text-muted-foreground"
          >
            {{ row.group === 'staged' ? 'No staged changes' : 'No changes' }}
          </p>
          <GitFileRow
            v-else-if="row.kind === 'file' && row.group === 'staged'"
            class="h-6"
            :path="row.change.path"
            :status="row.change.status"
            :selected="
              store.viewingDiffPath === row.change.path && store.viewingDiffStaged !== false
            "
            copyable
            data-testid="git-staged-file"
            @click="void store.openDiff(row.change.path, true)"
          >
            <Button
              variant="ghost"
              size="icon-sm"
              class="h-5 w-5 shrink-0 opacity-0 transition-opacity group-hover:opacity-100"
              title="Unstage Changes"
              data-testid="git-unstage-file"
              @click.stop="void store.unstage(row.change.path)"
            >
              <Minus :size="12" />
            </Button>
          </GitFileRow>
          <GitFileRow
            v-else-if="row.kind === 'file'"
            class="h-6"
            :path="row.change.path"
            :status="row.change.status"
            :selected="
              store.viewingDiffPath === row.change.path && store.viewingDiffStaged !== true
            "
            copyable
            data-testid="git-changed-file"
            @click="void store.openDiff(row.change.path, false)"
          >
            <Button
              variant="ghost"
              size="icon-sm"
              class="h-5 w-5 shrink-0 opacity-0 transition-opacity group-hover:opacity-100"
              title="Discard Changes"
              data-testid="git-discard-file"
              @click.stop="askDiscard(row.change.path)"
            >
              <Undo2 :size="12" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              class="h-5 w-5 shrink-0 opacity-0 transition-opacity group-hover:opacity-100"
              title="Stage Changes"
              data-testid="git-stage-file"
              @click.stop="void store.stage(row.change.path)"
            >
              <Plus :size="12" />
            </Button>
          </GitFileRow>
        </template>
        <div :style="{ height: `${rowWindow.bottomSpacerHeight.value}px` }" aria-hidden="true" />
      </div>
    </ScrollArea>

    <!-- Merge abort confirmation -->
    <Dialog :open="abortDialogOpen" @update:open="(v) => !abortSubmitting && (abortDialogOpen = v)">
      <DialogContent data-testid="git-merge-abort-dialog">
        <DialogHeader>
          <DialogTitle>Abort merge?</DialogTitle>
          <DialogDescription>
            This discards the in-progress merge and restores the working tree to its state before
            the merge. Local merge changes will be lost.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button
            variant="outline"
            :disabled="abortSubmitting"
            data-testid="git-merge-abort-cancel"
            @click="abortDialogOpen = false"
          >
            Cancel
          </Button>
          <Button
            variant="destructive"
            :disabled="abortSubmitting"
            data-testid="git-merge-abort-confirm"
            @click="void confirmAbort()"
          >
            {{ abortSubmitting ? 'Aborting…' : 'Abort merge' }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    <!-- Discard confirmation -->
    <Dialog :open="discardTargets !== null" @update:open="(v) => !v && (discardTargets = null)">
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{{ discardingAll ? 'Discard all changes' : 'Discard changes' }}</DialogTitle>
          <DialogDescription v-if="discardingAll" data-testid="git-discard-all-description">
            Are you sure you want to discard changes in
            <span class="font-medium text-foreground">{{
              discardTargets?.length === 1 ? '1 file' : `${discardTargets?.length ?? 0} files`
            }}</span
            >?
            <template v-if="untrackedDiscardCount > 0">
              {{
                untrackedDiscardCount === 1
                  ? '1 untracked file'
                  : `${untrackedDiscardCount} untracked files`
              }}
              will be deleted.
            </template>
            This cannot be undone.
          </DialogDescription>
          <DialogDescription v-else>
            Are you sure you want to discard changes in
            <span class="font-medium text-foreground">{{ discardTargets?.[0] }}</span
            >? This cannot be undone.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" @click="discardTargets = null">Cancel</Button>
          <Button variant="destructive" data-testid="git-discard-confirm" @click="confirmDiscard">
            {{ discardingAll ? 'Discard All' : 'Discard' }}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </div>
</template>
