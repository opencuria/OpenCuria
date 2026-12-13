<script setup lang="ts">
/**
 * Remote buttons of the commit box: a primary button running the action the
 * store suggests (publish, push, pull or sync; greyed out when up to date)
 * and a dropdown with Push, Pull and Sync. Operations run through the store,
 * which serializes them.
 */
import { computed } from 'vue'
import type { SuggestedRemoteAction } from '@opencuria/chat-core/gitModel'
import { useGitStore } from '@/stores/git'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { ArrowDown, ChevronDown, RefreshCw, Upload } from '@lucide/vue'

const store = useGitStore()

const PULL_TITLE = 'Fetch from the remote and merge into the current branch'
const SYNC_TITLE = 'Pull then push: fetch, merge, then push local commits'
const PUBLISH_TITLE = 'Publish the current branch to the remote'
const UP_TO_DATE_TITLE = 'Everything up to date'

/** Label and hint of the primary button per suggested action. */
const PRIMARY_ACTIONS: Record<SuggestedRemoteAction, { label: string; title: string }> = {
  publish: { label: 'Publish', title: PUBLISH_TITLE },
  push: { label: 'Push', title: 'Push to origin' },
  pull: { label: 'Pull', title: PULL_TITLE },
  sync: { label: 'Sync', title: SYNC_TITLE },
  none: { label: 'Push', title: UP_TO_DATE_TITLE },
}

const ahead = computed(() => store.currentBranch?.ahead ?? 0)
const behind = computed(() => store.currentBranch?.behind ?? 0)
const isBusy = computed(() => store.busyOperation !== null)
const isDetached = computed(() => store.currentRepo?.currentBranch === null)
const hasUpstream = computed(() => store.currentBranch?.upstream != null)
const needsPublish = computed(() => !isDetached.value && !hasUpstream.value)
/** Push is enabled for a checked-out branch that is ahead or has never
 *  been published (no upstream yet — first push sets the upstream). */
const canPush = computed(
  () => !isBusy.value && !isDetached.value && (ahead.value > 0 || !hasUpstream.value),
)
const canRemoteAction = computed(() => !isBusy.value && !isDetached.value)
const remoteDisabledReason = computed(() => {
  if (isBusy.value) return 'A git operation is already running'
  if (isDetached.value) return 'Not available while HEAD is detached'
  return ''
})
/** Pull/Sync need a tracking branch: without an upstream git has nothing
 *  to fetch into / merge from, so the items stay disabled until publish. */
const canTrackRemote = computed(() => canRemoteAction.value && hasUpstream.value)
const trackDisabledReason = computed(() => {
  if (!canRemoteAction.value) return remoteDisabledReason.value
  if (!hasUpstream.value) return 'Publish branch first'
  return ''
})
const pushTitle = computed(() => {
  if (remoteDisabledReason.value) return remoteDisabledReason.value
  if (needsPublish.value) return PUBLISH_TITLE
  if (ahead.value === 0) return UP_TO_DATE_TITLE
  return 'Push to origin'
})

/** Suggested remote action driving the primary button. */
const primaryAction = computed(() => store.suggestedRemoteAction)
const primary = computed(() => PRIMARY_ACTIONS[primaryAction.value])
const primaryTitle = computed(() => remoteDisabledReason.value || primary.value.title)
/** Enabled exactly when the suggested action is available; up to date stays disabled. */
const canPrimary = computed(() => {
  const action = primaryAction.value
  if (action === 'publish' || action === 'push') return canPush.value
  if (action === 'pull' || action === 'sync') return canTrackRemote.value
  return false
})
/** Commit counts next to the primary label. */
const primaryCount = computed(() => {
  const action = primaryAction.value
  if (action === 'sync' && (ahead.value > 0 || behind.value > 0)) {
    return `↓${String(behind.value)} ↑${String(ahead.value)}`
  }
  if (action === 'push' && ahead.value > 0) return String(ahead.value)
  if (action === 'pull' && behind.value > 0) return String(behind.value)
  return ''
})
const syncCount = computed(() =>
  [
    behind.value > 0 ? `↓${String(behind.value)}` : '',
    ahead.value > 0 ? `↑${String(ahead.value)}` : '',
  ]
    .filter((part) => part.length > 0)
    .join(' '),
)

async function doPush(): Promise<void> {
  if (!canPush.value) return
  await store.push()
}

async function doPull(): Promise<void> {
  if (!canTrackRemote.value) return
  await store.pull()
}

async function doSync(): Promise<void> {
  if (!canTrackRemote.value) return
  await store.sync()
}

const PRIMARY_RUNS: Record<SuggestedRemoteAction, () => Promise<void>> = {
  publish: doPush,
  push: doPush,
  pull: doPull,
  sync: doSync,
  none: () => Promise.resolve(),
}

/** Primary click dispatches to whatever the store suggests right now. */
async function doPrimary(): Promise<void> {
  await PRIMARY_RUNS[primaryAction.value]()
}
</script>

<template>
  <div class="flex shrink-0 items-center gap-1">
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger as-child>
          <span class="inline-flex">
            <Button
              variant="outline"
              size="sm"
              class="h-7 shrink-0 gap-1.5 rounded-r-none text-xs"
              :disabled="!canPrimary"
              :title="primaryTitle"
              data-testid="git-remote-primary"
              :data-action="primaryAction"
              @click="void doPrimary()"
            >
              <RefreshCw v-if="primaryAction === 'sync'" :size="12" />
              <ArrowDown v-else-if="primaryAction === 'pull'" :size="12" />
              <Upload v-else :size="12" />
              {{ primary.label }}
              <span v-if="primaryCount" class="text-muted-foreground">{{ primaryCount }}</span>
            </Button>
          </span>
        </TooltipTrigger>
        <TooltipContent v-if="!canPrimary && primaryTitle" side="bottom">
          {{ primaryTitle }}
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
    <DropdownMenu>
      <DropdownMenuTrigger as-child>
        <span class="inline-flex">
          <Button
            variant="outline"
            size="sm"
            class="h-7 w-7 shrink-0 rounded-l-none border-l-0 px-0"
            :disabled="!canRemoteAction"
            title="Remote actions: push, pull, sync"
            data-testid="git-remote-actions"
          >
            <ChevronDown :size="12" />
          </Button>
        </span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem
          data-testid="git-push"
          :disabled="!canPush"
          :title="pushTitle"
          @click="void doPush()"
        >
          <Upload :size="13" />
          {{ needsPublish ? 'Publish' : 'Push' }}
          <span v-if="ahead > 0" class="ml-auto text-muted-foreground">{{ ahead }}</span>
        </DropdownMenuItem>
        <DropdownMenuItem
          data-testid="git-pull"
          :disabled="!canTrackRemote"
          :title="trackDisabledReason || PULL_TITLE"
          @click="void doPull()"
        >
          <ArrowDown :size="13" />
          Pull
          <span v-if="behind > 0" class="ml-auto text-muted-foreground">{{ behind }}</span>
        </DropdownMenuItem>
        <DropdownMenuItem
          data-testid="git-sync"
          :disabled="!canTrackRemote"
          :title="trackDisabledReason || SYNC_TITLE"
          @click="void doSync()"
        >
          <RefreshCw :size="13" />
          Sync
          <span v-if="syncCount" class="ml-auto text-muted-foreground">{{ syncCount }}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  </div>
</template>
