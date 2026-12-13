<script setup lang="ts">
import { onMounted, ref, computed } from 'vue'
import { useRouter } from 'vue-router'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useRunnerStore } from '@/stores/runners'
import { usePolling } from '@/composables/usePolling'
import type { VmSystemMetrics } from '@opencuria/client/types/runners'
import type { Workspace } from '@opencuria/client/types/workspaces'
import WorkspaceList from '@/components/workspaces/WorkspaceList.vue'
import CreateWorkspaceDialog from '@/components/workspaces/CreateWorkspaceDialog.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Container, Filter, Plus, Search, SearchX } from '@lucide/vue'
import { getRunnerMetricsLatest } from '@/services/runners.api'

const workspaceStore = useWorkspaceStore()
const runnerStore = useRunnerStore()
const router = useRouter()

function openWorkspace(workspace: Workspace): void {
  void router.push({ name: 'workspace-detail', params: { id: workspace.id } })
}

const searchQuery = ref('')
const showDeleted = ref(false)
const createOpen = ref(false)
const warningWorkspaceIds = ref<Record<string, boolean>>({})

const VM_WARNING_THRESHOLD_PERCENT = 80

function toPercent(used: number, total: number): number {
  if (total <= 0) return 0
  return (used / total) * 100
}

// Disk fullness is shown by the card's own storage meter (guest filesystem);
// VM disk metrics only describe the host-side overlay allocation.
function isVmMetricWarning(metric: VmSystemMetrics): boolean {
  // Missing counters (the runner could not read them) never warn.
  return (
    (metric.cpu_usage_percent ?? 0) >= VM_WARNING_THRESHOLD_PERCENT ||
    toPercent(metric.ram_used_bytes ?? 0, metric.ram_total_bytes ?? 0) >=
      VM_WARNING_THRESHOLD_PERCENT
  )
}

async function fetchWorkspaceMetrics(): Promise<void> {
  const warnings: Record<string, boolean> = {}
  const metricsPerRunner = await Promise.all(
    runnerStore.runners.map(async (runner) => {
      try {
        return await getRunnerMetricsLatest(runner.id)
      } catch {
        return null
      }
    }),
  )

  for (const metrics of metricsPerRunner) {
    if (!metrics?.vm_metrics) continue
    for (const [workspaceId, vmMetric] of Object.entries(metrics.vm_metrics)) {
      if (isVmMetricWarning(vmMetric)) warnings[workspaceId] = true
    }
  }

  warningWorkspaceIds.value = warnings
}

// ChatSidebar owns workspace-list loading/polling across authenticated routes.
// Keep this view's poll scoped to page-specific runner metrics to avoid a
// second GET /workspaces request while the shared sidebar is mounted.
const { start } = usePolling(fetchWorkspaceMetrics, 10000)

const filteredWorkspaces = computed(() => {
  let workspaces = workspaceStore.workspaces

  if (!showDeleted.value) {
    workspaces = workspaces.filter((w) => w.status !== 'deleted')
  }

  // Apply search filter
  if (searchQuery.value.trim()) {
    const query = searchQuery.value.toLowerCase()
    workspaces = workspaces.filter(
      (w) => w.name.toLowerCase().includes(query) || w.id.toLowerCase().includes(query),
    )
  }

  return workspaces
})

onMounted(async () => {
  // Ensure runners are loaded (for Create dialog dropdown)
  if (!runnerStore.runners.length) {
    await runnerStore.fetchRunners()
  }
  start()
})
</script>

<template>
  <div class="space-y-6">
    <!-- Page header -->
    <div class="flex flex-col items-start gap-4 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <h2 class="text-xl font-semibold text-foreground">Workspaces</h2>
        <p class="text-sm text-muted-foreground mt-1">
          Manage workspaces running AI coding agents on your repositories.
        </p>
      </div>
      <CreateWorkspaceDialog v-model:open="createOpen" />
    </div>

    <!-- Search and Filter Bar -->
    <div
      v-if="workspaceStore.workspaces.length"
      class="flex flex-col sm:flex-row gap-4 items-start sm:items-center"
    >
      <!-- Search Input -->
      <div class="relative flex-1 w-full">
        <Search
          :size="18"
          class="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground pointer-events-none"
        />
        <Input v-model="searchQuery" placeholder="Search by name or ID..." class="pl-10" />
      </div>

      <!-- Filter: Show Removed -->
      <div
        class="flex items-center gap-3 px-4 py-2.5 rounded-md border border-border bg-muted/30 hover:bg-muted/50 transition-colors cursor-pointer select-none"
        @click="showDeleted = !showDeleted"
      >
        <div
          :class="[
            'w-5 h-5 rounded border-2 flex items-center justify-center transition-all',
            showDeleted ? 'bg-primary border-primary' : 'bg-background border-border',
          ]"
        >
          <svg
            v-if="showDeleted"
            class="w-3 h-3 text-white"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <polyline
              points="20 6 9 17 4 12"
              stroke-width="3"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
        </div>
        <div class="flex items-center gap-2">
          <Filter :size="16" class="text-muted-foreground" />
          <span class="text-sm font-medium text-foreground">Show deleted workspaces</span>
        </div>
      </div>
    </div>

    <!-- Results Count -->
    <div v-if="workspaceStore.workspaces.length" class="text-sm text-muted-foreground">
      Showing {{ filteredWorkspaces.length }} of {{ workspaceStore.workspaces.length }} workspaces
    </div>

    <!-- First load only; later polls refresh the list in place. -->
    <div
      v-if="!workspaceStore.loaded && !workspaceStore.workspaces.length"
      class="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3"
      aria-label="Loading workspaces"
      data-testid="workspaces-loading"
    >
      <div class="h-44 animate-pulse rounded-xl bg-muted/60" />
      <div class="hidden h-44 animate-pulse rounded-xl bg-muted/40 md:block" />
      <div class="hidden h-44 animate-pulse rounded-xl bg-muted/30 xl:block" />
    </div>

    <!-- Error -->
    <div
      v-else-if="workspaceStore.error"
      class="rounded-md border border-error/30 bg-error-muted px-4 py-3 text-sm text-error"
    >
      {{ workspaceStore.error }}
    </div>

    <div
      v-else-if="!workspaceStore.workspaces.length"
      class="rounded-xl border border-dashed border-foreground/15"
      data-testid="workspaces-empty"
    >
      <EmptyState
        :icon="Container"
        title="No workspaces yet"
        description="A workspace is an isolated VM with a terminal, desktop and Git. Agents work on your repositories inside it."
        class="py-16"
      >
        <template #action>
          <Button data-testid="workspaces-empty-create" @click="createOpen = true">
            <Plus />Create workspace
          </Button>
        </template>
      </EmptyState>
    </div>

    <EmptyState
      v-else-if="!filteredWorkspaces.length"
      :icon="SearchX"
      title="No matching workspaces"
      :description="
        searchQuery.trim()
          ? `Nothing matches “${searchQuery.trim()}”. Try the name or ID.`
          : 'Only deleted workspaces are left. Show them with the filter above.'
      "
      data-testid="workspaces-no-results"
    >
      <template v-if="searchQuery.trim()" #action>
        <Button variant="outline" size="sm" @click="searchQuery = ''">Clear search</Button>
      </template>
    </EmptyState>

    <!-- Workspace list -->
    <WorkspaceList
      v-else
      :workspaces="filteredWorkspaces"
      :warning-workspace-ids="warningWorkspaceIds"
      @select="openWorkspace"
    />
  </div>
</template>
