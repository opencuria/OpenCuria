<script setup lang="ts">
import { errorMessage } from '@opencuria/client/failures'
import { computed, nextTick, ref, watch } from 'vue'
import { useIntervalFn, useNow } from '@vueuse/core'
import { Camera, Clock, Layers, RefreshCw, Search, Server, TriangleAlert } from '@lucide/vue'
import type {
  Runner,
  RunnerSystemMetrics,
  DeletionTarget,
  RunnerStorageGeneration,
} from '@opencuria/client/types/runners'
import { useAuthStore } from '@/stores/auth'
import { useRunnerStorage } from '@/composables/useRunnerStorage'
import { cancelDeletion } from '@/services/runnerStorage.api'
import { updateRunnerImageBuild } from '@/services/workspaces.api'
import {
  buildRunnerTopology,
  projectRunnerTopology,
  type RunnerTopologyNode,
} from '@/lib/runnerTopology'
import { currentRunnerDefault } from '@/lib/runnerPresentation'
import { canManageRunner } from '@opencuria/chat-core/runnerAccess'
import { formatRelativeTime } from '@/lib/utils'
import { prefersReducedMotion } from '@/lib/composerTransition'
import { runnerActivityGroups } from '@/lib/runnerActivity'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Skeleton } from '@/components/ui/skeleton'
import DetailHeader from '@/components/common/DetailHeader.vue'
import ImageDeletionDialog from '@/components/images/ImageDeletionDialog.vue'
import EditRunnerResourcesDialog from './EditRunnerResourcesDialog.vue'
import RunnerAdminActions from './RunnerAdminActions.vue'
import RunnerSoftwareSection from './RunnerSoftwareSection.vue'
import RunnerResourceOverview from './RunnerResourceOverview.vue'
import RunnerDependencyMap from './RunnerDependencyMap.vue'
import RunnerStorageDonut from './RunnerStorageDonut.vue'
import RunnerNodeInspector from './RunnerNodeInspector.vue'
import RunnerActivityList from './RunnerActivityList.vue'
import RunnerImageRow from './RunnerImageRow.vue'
import RunnerInventoryState from './RunnerInventoryState.vue'
import RunnerResourceList from './RunnerResourceList.vue'

const props = defineProps<{ runner: Runner; initialTab?: 'overview' | 'activities' }>()
const emit = defineEmits<{ back: [] }>()
const auth = useAuthStore()
const runnerId = computed(() => props.runner.id)
const { data, deletions, error, loading, refreshPending, load, refresh } =
  useRunnerStorage(runnerId)
const tab = ref<'overview' | 'inventory' | 'activities'>(props.initialTab ?? 'overview')
const freshMetrics = ref<RunnerSystemMetrics | null>(null)
const inventoryQuery = ref('')
const showDeleted = ref(false)
const selectedKey = ref<string | null>(null)
const target = ref<DeletionTarget | null>(null)
const targetName = ref('')
const busy = ref(false)
const cockpit = ref<HTMLElement | null>(null)
const scanBusy = ref(false)
const actionError = ref('')
const online = computed(() => props.runner.status === 'online')
const manages = computed(() => canManageRunner(props.runner, auth))
const now = useNow({ scheduler: (update) => useIntervalFn(update, 15_000) })
const confirmedRuntimes = computed(() =>
  (data.value?.runtimes ?? []).map((runtime) => {
    const times = [runtime.collected_at, runtime.received_at].map((value) =>
      value ? Date.parse(value) : NaN,
    )
    const recent = times.every(
      (time) =>
        Number.isFinite(time) &&
        time <= now.value.getTime() &&
        now.value.getTime() - time < 300_000,
    )
    return {
      ...runtime,
      fresh: runtime.fresh && online.value && !!data.value?.runner_online && !error.value && recent,
    }
  }),
)
const stored = computed(() => data.value?.generations.filter((i) => i.status !== 'deleted') ?? [])
const deleted = computed(() => data.value?.generations.filter((i) => i.status === 'deleted') ?? [])
const visibleRuntimes = confirmedRuntimes
const visibleGenerations = stored
const topology = computed(() =>
  buildRunnerTopology(data.value?.runtimes ?? [], data.value?.generations ?? []),
)
const presentation = computed(() => projectRunnerTopology(topology.value))
const visibleTopology = computed(() => {
  const nodes = presentation.value.nodes.filter((node) => node.generation?.status !== 'deleted')
  const keys = new Set(nodes.map((node) => node.key))
  return {
    ...presentation.value,
    nodes,
    edges: presentation.value.edges.filter((edge) => keys.has(edge.from) && keys.has(edge.to)),
  }
})
const selected = computed(
  () =>
    presentation.value.nodes.find((n) => n.key === selectedKey.value) ??
    topology.value.nodes.find((n) => n.key === selectedKey.value) ??
    null,
)
const presentationSelectedKey = computed(() =>
  selectedKey.value
    ? (presentation.value.physicalToPresentation?.get(selectedKey.value) ?? selectedKey.value)
    : null,
)
const knownWorkspaces = computed(
  () => new Set(topology.value.nodes.flatMap((n) => (n.workspace ? [n.workspace.id] : []))).size,
)
const resourceCount = computed(
  () => data.value?.runtimes.reduce((sum, r) => sum + r.resources.length, 0) ?? 0,
)
const inventoryState = computed(() => {
  if (!data.value) return 'Inventory unavailable'
  if (!data.value.runner_online || !online.value) return 'Runner offline · Last confirmed inventory'
  if (!data.value.latest_complete || !data.value.runtimes.length)
    return 'Partial / unavailable inventory'
  if (confirmedRuntimes.value.some((r) => !r.fresh)) return 'Stale inventory'
  return 'Recent inventory · Cached, not live'
})
const inventoryUncertain = computed(
  () =>
    !online.value ||
    !data.value?.runner_online ||
    !data.value.latest_complete ||
    !data.value.runtimes.length ||
    confirmedRuntimes.value.some((r) => !r.fresh),
)
const lastInventory = computed(
  () =>
    data.value?.runtimes
      .map((r) => r.collected_at)
      .filter((t): t is string => !!t && Number.isFinite(Date.parse(t)))
      .sort()
      .slice(-1)[0],
)
const inventoryProblems = computed(
  () => data.value?.runtimes.reduce((sum, r) => sum + (r.diagnostics?.errors.length ?? 0), 0) ?? 0,
)
const activityGroups = computed(() => runnerActivityGroups(data.value?.activities))
const activityProblems = computed(() => activityGroups.value.attention.length)
const activeActivities = computed(() => activityProblems.value + activityGroups.value.active.length)
/** `value` unless it is missing or empty. */
function filled(value: string | null | undefined): string | undefined {
  return value === null || value === '' ? undefined : value
}
/** Versions of one image stay together, newest first. */
function byVersionLine(images: RunnerStorageGeneration[]): RunnerStorageGeneration[] {
  const line = (i: RunnerStorageGeneration) =>
    filled(i.captured_image_id) ?? filled(i.build_job_id) ?? i.id
  const lineName = (i: RunnerStorageGeneration) => filled(i.line_name) ?? i.name
  return [...images].sort(
    (a, b) =>
      lineName(a).localeCompare(lineName(b)) ||
      line(a).localeCompare(line(b)) ||
      (b.generation ?? 0) - (a.generation ?? 0),
  )
}
const inventoryGroups = computed(() => {
  const term = inventoryQuery.value.trim().toLowerCase()
  const matches = (image: RunnerStorageGeneration) =>
    [image.name, image.definition_name, image.id, image.runner_ref].some((t) =>
      t?.toLowerCase().includes(term),
    )
  return [
    {
      name: 'Base / build images',
      icon: Layers,
      images: byVersionLine(
        stored.value.filter((i) => i.origin_type !== 'workspace_capture' && matches(i)),
      ),
    },
    {
      name: 'Captured images',
      icon: Camera,
      images: byVersionLine(
        stored.value.filter((i) => i.origin_type === 'workspace_capture' && matches(i)),
      ),
    },
    ...(showDeleted.value
      ? [{ name: 'Deleted history', icon: Clock, images: deleted.value.filter(matches) }]
      : []),
  ]
})
const inventoryResources = computed(() =>
  topology.value.nodes.filter(
    (n) =>
      n.resource &&
      [n.label, n.resource.physical_id, ...n.resource.aliases].some((t) =>
        t.toLowerCase().includes(inventoryQuery.value.trim().toLowerCase()),
      ),
  ),
)
watch(selectedKey, async (key) => {
  if (!key) return
  await nextTick()
  const heading = cockpit.value?.querySelector<HTMLElement>('[data-testid=runner-inspector] h4')
  heading?.scrollIntoView({
    block: 'nearest',
    behavior: prefersReducedMotion() ? 'auto' : 'smooth',
  })
})
function selectNode(node: RunnerTopologyNode) {
  selectedKey.value = node.key
}
function selectImage(image: RunnerStorageGeneration) {
  selectedKey.value =
    presentation.value.nodes.find((n) => n.generation?.id === image.id)?.key ?? null
}
function requestDelete(value: DeletionTarget, name: string) {
  target.value = value
  targetName.value = name
}
async function scan() {
  if (scanBusy.value || refreshPending.value) return
  scanBusy.value = true
  try {
    await refresh()
  } finally {
    scanBusy.value = false
  }
}
async function cancel(id: string) {
  if (busy.value || !deletions.value.find((d) => d.id === id)?.can_cancel) return
  busy.value = true
  actionError.value = ''
  try {
    await cancelDeletion(id)
    await load()
  } catch (e) {
    actionError.value = errorMessage(e, 'Cancellation refused')
  } finally {
    busy.value = false
  }
}
async function rebuild(definition: string) {
  const image = stored.value.find((i) => i.definition_id === definition && currentRunnerDefault(i))
  if (
    busy.value ||
    !image ||
    ['pending_deletion', 'deleting'].includes(image.status) ||
    stored.value.some(
      (i) =>
        i.build_job_id === image.build_job_id &&
        i.is_pending &&
        ['pending', 'building', 'creating'].includes(i.status),
    )
  )
    return
  busy.value = true
  actionError.value = ''
  try {
    await updateRunnerImageBuild(definition, props.runner.id, { action: 'rebuild' })
    await load()
  } catch (e) {
    actionError.value = errorMessage(e, 'Rebuild refused')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div ref="cockpit" class="min-w-0 space-y-5 text-sm" data-testid="runner-cockpit">
    <DetailHeader
      :title="runner.name || runner.id.slice(0, 8)"
      back-label="Back to runners"
      :icon="Server"
      @back="emit('back')"
    >
      <template #meta>
        <span class="inline-flex items-center gap-1.5"
          ><span
            class="size-1.5 rounded-full"
            :class="online ? 'bg-success' : 'bg-muted-foreground'"
          />{{ online ? 'Online' : 'Offline' }}</span
        >
        <span
          >{{ online ? 'Connected' : 'Last seen' }}
          {{ formatRelativeTime(online ? runner.connected_at : runner.disconnected_at) }}</span
        >
      </template>
      <template #actions>
        <EditRunnerResourcesDialog v-if="manages" :runner="runner" />
        <Button variant="outline" size="sm" :disabled="scanBusy || refreshPending" @click="scan"
          ><RefreshCw :class="{ 'animate-spin': scanBusy || refreshPending }" />{{
            refreshPending ? 'Scan queued' : 'Refresh inventory'
          }}</Button
        >
        <RunnerAdminActions v-if="manages" :runner="runner" @deleted="emit('back')" />
      </template>
    </DetailHeader>
    <RunnerSoftwareSection :runner="runner" />
    <div
      v-if="error"
      role="alert"
      class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-2 text-xs text-destructive"
    >
      <span>{{ error }}</span
      ><Button variant="outline" size="sm" :disabled="loading" @click="load"
        >Retry inspection</Button
      >
    </div>
    <div
      v-if="actionError"
      role="alert"
      class="rounded-lg border border-destructive/20 bg-destructive/5 px-3 py-2 text-xs text-destructive"
    >
      {{ actionError }}
    </div>
    <p v-if="refreshPending" role="status" class="text-xs text-muted-foreground">
      Scan queued · awaiting a new complete inventory{{
        online ? '' : ' when the runner reconnects'
      }}.
    </p>
    <Tabs v-model="tab" class="min-w-0 gap-4">
      <div class="flex flex-wrap items-center justify-between gap-2 border-b border-border pb-1">
        <TabsList variant="line" aria-label="Runner detail views">
          <TabsTrigger value="overview">Overview</TabsTrigger
          ><TabsTrigger value="inventory">Inventory</TabsTrigger
          ><TabsTrigger value="activities"
            >Activities<span
              v-if="activeActivities"
              class="rounded-full bg-muted px-1.5 text-[10px] tabular-nums"
              >{{ activeActivities }}</span
            ></TabsTrigger
          >
        </TabsList>
      </div>
      <TabsContent value="overview" class="min-w-0 space-y-5">
        <RunnerResourceOverview
          :runner="runner"
          :runtimes="confirmedRuntimes"
          @sample="freshMetrics = $event"
        />
        <div
          v-if="inventoryProblems || activityProblems"
          class="flex flex-wrap gap-2"
          aria-label="Runner attention"
        >
          <Button
            v-if="inventoryProblems"
            variant="outline"
            size="sm"
            class="border-warning/30 text-warning"
            @click="tab = 'inventory'"
            ><TriangleAlert />Inventory diagnostics · {{ inventoryProblems }}</Button
          >
          <Button
            v-if="activityProblems"
            variant="outline"
            size="sm"
            class="border-warning/30 text-warning"
            @click="tab = 'activities'"
            ><TriangleAlert />{{
              `${activityProblems} ${activityProblems === 1 ? 'activity needs' : 'activities need'} attention`
            }}</Button
          >
        </div>
        <RunnerStorageDonut
          v-if="data"
          :runtimes="visibleRuntimes"
          :topology="visibleTopology"
          :selected-key="presentationSelectedKey"
          @select="selectNode"
        />
        <section class="min-w-0 space-y-3" aria-label="Runner dependencies">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 class="text-sm font-semibold">Dependencies</h3>
              <p class="mt-1 text-xs text-muted-foreground">
                {{ knownWorkspaces }} known workspaces · {{ stored.length }} images ·
                {{ resourceCount }} physical resources
              </p>
            </div>
            <div class="text-right text-[11px] text-muted-foreground">
              <p role="status" :class="inventoryUncertain ? 'text-warning' : ''">
                {{ inventoryState }}
              </p>
              <p v-if="lastInventory">Collected {{ formatRelativeTime(lastInventory) }}</p>
            </div>
          </div>
          <div
            v-if="loading && !data"
            class="grid grid-cols-2 gap-4"
            role="status"
            aria-label="Loading last confirmed inventory"
          >
            <Skeleton v-for="i in 2" :key="i" class="h-32 rounded-lg" />
          </div>
          <RunnerDependencyMap
            v-else
            :runtimes="visibleRuntimes"
            :generations="visibleGenerations"
            :topology="visibleTopology"
            :selected-key="presentationSelectedKey"
            :vm-metrics="freshMetrics?.vm_metrics ?? undefined"
            :metrics-timestamp="freshMetrics?.timestamp"
            @select="selectNode"
          />
          <RunnerNodeInspector
            v-if="selected"
            :node="selected"
            :generations="data?.generations ?? []"
            :busy="busy"
            :viewer-id="String(auth.user?.id ?? '')"
            @close="selectedKey = null"
            @rebuild="rebuild"
            @delete="requestDelete"
          />
        </section>
      </TabsContent>
      <TabsContent value="inventory" class="min-w-0 space-y-5">
        <div class="flex min-w-0 flex-wrap items-center gap-2">
          <div class="relative min-w-0 flex-1 basis-48">
            <Search
              class="pointer-events-none absolute left-3 top-2.5 size-4 text-muted-foreground"
            /><Input
              v-model="inventoryQuery"
              class="pl-9"
              aria-label="Search inventory"
              placeholder="Find an image or resource…"
            />
          </div>
          <Button
            v-if="deleted.length"
            variant="outline"
            size="sm"
            :aria-pressed="showDeleted"
            @click="showDeleted = !showDeleted"
            >{{ showDeleted ? 'Hide' : 'Show' }} deleted history ({{ deleted.length }})</Button
          >
        </div>
        <RunnerInventoryState
          :state="inventoryState"
          :uncertain="inventoryUncertain"
          :snapshot-id="data?.latest_snapshot_id"
          :runtimes="visibleRuntimes"
        />
        <section v-for="group in inventoryGroups" :key="group.name" class="space-y-2">
          <h3 class="flex items-center gap-2 text-xs font-semibold text-muted-foreground">
            <component :is="group.icon" :size="14" />{{ group.name }} · {{ group.images.length }}
          </h3>
          <div
            v-if="group.images.length"
            class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card"
          >
            <RunnerImageRow
              v-for="image in group.images"
              :key="image.id"
              :image="image"
              :pressed="selected?.generation?.id === image.id"
              @select="selectImage"
            />
          </div>
          <p v-else class="py-2 text-xs text-muted-foreground">No matching generations.</p>
        </section>
        <RunnerResourceList
          :nodes="inventoryResources"
          :default-open="!!inventoryQuery"
          @select="selectNode"
        />
        <RunnerNodeInspector
          v-if="selected"
          :node="selected"
          :generations="data?.generations ?? []"
          :busy="busy"
          :viewer-id="String(auth.user?.id ?? '')"
          @close="selectedKey = null"
          @rebuild="rebuild"
          @delete="requestDelete"
        />
      </TabsContent>
      <TabsContent value="activities" class="min-w-0 space-y-4"
        ><RunnerActivityList
          v-if="data"
          :data="data"
          :deletions="deletions"
          :busy="busy"
          @changed="load"
          @cancel="cancel"
          @review="requestDelete"
        />
        <p v-else class="text-xs text-muted-foreground">
          Activity inventory unavailable.
        </p></TabsContent
      >
    </Tabs>
    <ImageDeletionDialog
      :target="target"
      :name="targetName"
      @close="target = null"
      @requested="load"
    />
  </div>
</template>
