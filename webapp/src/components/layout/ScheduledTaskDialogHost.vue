<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { onEvent, onReconnect } from '@/services/socket'
import { usePolling } from '@/composables/usePolling'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { useAuthStore } from '@/stores/auth'
import { lazyDialog } from '@/components/common/lazyComponent'
const ScheduledTaskDialog = lazyDialog(
  () => import('@/components/scheduled-tasks/ScheduledTaskDialog.vue'),
)

const route = useRoute()
const router = useRouter()
const taskStore = useScheduledTaskStore()
const authStore = useAuthStore()
let lastHandledQuery: string | null = null
let stripping = false
let opener: HTMLElement | null = null
let disposed = false
let refreshTimer: ReturnType<typeof setTimeout> | null = null

async function fetchTasks(): Promise<void> {
  await taskStore.refresh()
}
const { start, stop } = usePolling(fetchTasks, 15_000)
const cleanupReconnect = onReconnect(() => {
  void fetchTasks().catch(() => undefined)
})
// Session events precede some ledger writes. Coalesce bursts and let the
// dispatch settle before reading its state; polling repairs missed events.
function scheduleRefresh(): void {
  if (refreshTimer !== null) clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    void taskStore.refresh(true).catch(() => undefined)
  }, 250)
}
const cleanupStatus = onEvent('harness.session_status', scheduleRefresh)
const cleanupConversations = onEvent('harness.conversations_changed', scheduleRefresh)
const open = computed(() => taskStore.dialogOpen)

/** The query still asks for `raw` and the host is alive. */
function queryIsCurrent(raw: string): boolean {
  return !disposed && route.query['scheduledTask'] === raw
}

/** Load the task list when it is empty; false when loading failed. */
async function ensureTasksLoaded(): Promise<boolean> {
  if (taskStore.tasks.length) return true
  try {
    await taskStore.refresh()
    return true
  } catch {
    return false
  }
}

/** Open the task `raw` names (an id or `latest`); false when the query went stale. */
async function openTaskFromQuery(raw: string): Promise<boolean> {
  const organizationId = authStore.activeOrganizationId
  const loaded = await ensureTasksLoaded()
  if (!queryIsCurrent(raw) || organizationId !== authStore.activeOrganizationId) return false
  const taskId = raw === 'latest' ? taskStore.tasks[0]?.id : raw
  if (taskId) taskStore.openTask(taskId)
  else if (!loaded) taskStore.openTask(raw)
  else {
    taskStore.loadError = 'No scheduled tasks are available.'
    taskStore.openTask('latest')
  }
  return true
}

/** Drop the handled query parameter without a history entry. */
function stripTaskQuery(): void {
  const query = { ...route.query }
  delete query['scheduledTask']
  stripping = true
  void router
    .replace({ path: route.path, query })
    .catch(() => undefined)
    .finally(() => {
      stripping = false
    })
}

async function openFromQuery(): Promise<void> {
  const raw = route.query['scheduledTask']
  if (typeof raw !== 'string' || !raw || stripping || raw === lastHandledQuery) return
  lastHandledQuery = raw
  if (raw === 'new') taskStore.openNew()
  else if (!(await openTaskFromQuery(raw))) return
  if (!queryIsCurrent(raw)) return
  await nextTick()
  if (queryIsCurrent(raw)) stripTaskQuery()
}

watch(
  () => route.query['scheduledTask'],
  (value) => {
    if (typeof value === 'string' && value) void openFromQuery()
    else lastHandledQuery = null
  },
)
onMounted(() => {
  start()
  void openFromQuery()
})

function handleOpenChange(value: boolean): void {
  if (value) {
    taskStore.dialogOpen = true
    return
  }
  taskStore.closeDialog()
}

watch(open, async (isOpen) => {
  if (isOpen) {
    opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    return
  }
  const target = opener
  opener = null
  if (!target) return
  await nextTick()
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      if (target.isConnected) target.focus()
    }),
  )
})

onUnmounted(() => {
  disposed = true
  stop()
  cleanupReconnect()
  cleanupStatus()
  cleanupConversations()
  if (refreshTimer !== null) clearTimeout(refreshTimer)
})
</script>

<template>
  <ScheduledTaskDialog v-if="open" :open="open" @update:open="handleOpenChange" />
</template>
