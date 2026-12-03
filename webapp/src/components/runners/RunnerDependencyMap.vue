<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { HardDrive, Image, Monitor, Search } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  buildRunnerTopology,
  projectRunnerTopology,
  topologyPath,
  type RunnerTopology,
  type RunnerTopologyNode,
} from '@/lib/runnerTopology'
import RunnerTopologyNodeCard from './RunnerTopologyNodeCard.vue'
import type { NodeRelation } from './RunnerTopologyNodeCard.vue'
import { edgeCurve, isOtherNode, needsAttention, nodeMatches } from './topologyNodeView'
import type {
  VmSystemMetrics,
  RunnerStorageGeneration,
  RunnerStorageRuntime,
} from '@opencuria/client/types/runners'

const props = defineProps<{
  runtimes: RunnerStorageRuntime[]
  generations: RunnerStorageGeneration[]
  topology?: RunnerTopology
  selectedKey?: string | null
  vmMetrics?: Record<string, VmSystemMetrics> | undefined
  metricsTimestamp?: string | undefined
}>()
const emit = defineEmits<{ select: [node: RunnerTopologyNode] }>()
const graph = computed(
  () =>
    props.topology ?? projectRunnerTopology(buildRunnerTopology(props.runtimes, props.generations)),
)
const query = ref('')
const showOther = ref(false)
const showAll = ref(false)
const localSelection = ref<string | null>(null)
const selected = computed(() => {
  const key = props.selectedKey === undefined ? localSelection.value : props.selectedKey
  return key ? (graph.value.physicalToPresentation?.get(key) ?? key) : key
})
const selectedPath = computed(() =>
  topologyPath(selected.value ? [selected.value] : [], graph.value.edges),
)
const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return term ? graph.value.nodes.filter((node) => nodeMatches(node, term)) : []
})
const matchedPath = computed(() =>
  topologyPath(
    matches.value.map((n) => n.key),
    graph.value.edges,
  ),
)
const otherCount = computed(() => graph.value.nodes.filter(isOtherNode).length)
const eligible = computed(() =>
  graph.value.nodes.filter((node) => {
    if (query.value.trim()) return matchedPath.value.has(node.key)
    return (
      !isOtherNode(node) ||
      showOther.value ||
      needsAttention(node) ||
      selectedPath.value.has(node.key)
    )
  }),
)
const visible = computed(() => {
  if (showAll.value || query.value.trim()) return eligible.value
  // A focused path remains visible even beyond the initial preview.
  const preview = new Set(
    [0, 1, 2].flatMap((column) =>
      eligible.value
        .filter((n) => displayColumn(n) === column)
        .slice(0, 12)
        .map((n) => n.key),
    ),
  )
  return eligible.value.filter(
    (n) => preview.has(n.key) || selectedPath.value.has(n.key) || needsAttention(n),
  )
})
const visibleEdges = computed(() => {
  const keys = new Set(visible.value.map((n) => n.key))
  return graph.value.edges.filter((e) => keys.has(e.from) && keys.has(e.to))
})
const columns = computed(() => [
  { title: 'Workspaces', column: 0, icon: Monitor },
  ...(visible.value.some(isOtherNode)
    ? [{ title: 'Other resources', column: 1, icon: HardDrive }]
    : []),
  { title: 'Images', column: 2, icon: Image },
])
function displayColumn(node: RunnerTopologyNode): number {
  return isOtherNode(node) ? 1 : node.column
}
const canvas = ref<HTMLElement | null>(null)
const markerId = `topology-arrow-${useId().replace(/[^a-zA-Z0-9-]/g, '')}`
const lines = ref<{ key: string; d: string; usage: boolean; highlighted: boolean }[]>([])
let observer: ResizeObserver | undefined
let disposed = false
async function measure() {
  await nextTick()
  if (disposed || !canvas.value) return
  const root = canvas.value.getBoundingClientRect()
  const elements = new Map<string, DOMRect>()
  canvas.value.querySelectorAll<HTMLElement>('[data-node-key]').forEach((element) => {
    const key = element.dataset['nodeKey']
    if (key) elements.set(key, element.getBoundingClientRect())
    observer?.observe(element)
  })
  lines.value = visibleEdges.value.flatMap((edge) => {
    const from = elements.get(edge.from)
    const to = elements.get(edge.to)
    if (!from || !to) return []
    return [
      {
        key: JSON.stringify(edge),
        d: edgeCurve(from, to, root),
        usage: edge.kind === 'usage',
        highlighted: selectedPath.value.has(edge.from) && selectedPath.value.has(edge.to),
      },
    ]
  })
}
function remeasure(): void {
  void measure()
}
watch(
  [visible, selectedPath],
  () => {
    observer?.disconnect()
    if (canvas.value) observer?.observe(canvas.value)
    void measure()
  },
  { flush: 'post' },
)
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(remeasure)
    if (canvas.value) observer.observe(canvas.value)
  }
  window.addEventListener('resize', remeasure)
  void measure()
})
onBeforeUnmount(() => {
  disposed = true
  observer?.disconnect()
  window.removeEventListener('resize', remeasure)
})
function select(node: RunnerTopologyNode) {
  localSelection.value = node.key
  emit('select', node)
}
function nodeLabel(key: string) {
  return graph.value.nodes.find((n) => n.key === key)?.label ?? 'Unknown resource'
}
function observationRecent(node: RunnerTopologyNode): boolean {
  return !!node.resource && props.runtimes.some((runtime) => runtime.fresh)
}
function relationsOf(node: RunnerTopologyNode): NodeRelation[] {
  return visibleEdges.value
    .filter((edge) => edge.from === node.key)
    .map((edge) => ({ to: edge.to, usage: edge.kind === 'usage', label: nodeLabel(edge.to) }))
}
</script>

<template>
  <div class="dependency-map min-w-0 space-y-3">
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <div class="relative min-w-0 flex-1 basis-48">
        <Search class="pointer-events-none absolute left-3 top-2.5 size-4 text-muted-foreground" />
        <Input
          v-model="query"
          aria-label="Search dependency map"
          placeholder="Find a workspace, disk or image…"
          class="pl-9"
        />
      </div>
      <Button
        v-if="otherCount"
        variant="outline"
        size="sm"
        :aria-expanded="showOther"
        @click="showOther = !showOther"
        >Other resources ({{ otherCount }})</Button
      >
    </div>
    <p v-if="query.trim()" role="status" class="text-xs text-muted-foreground">
      {{ matches.length }} matches · showing their dependency paths
    </p>
    <div ref="canvas" class="topology-canvas relative rounded-xl border bg-muted/40 p-3">
      <svg
        class="topology-lines pointer-events-none absolute inset-0 h-full w-full overflow-visible"
        aria-hidden="true"
      >
        <defs>
          <marker
            :id="markerId"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 0 L 10 5 L 0 10 z" fill="context-stroke" />
          </marker>
        </defs>
        <path
          v-for="line in lines"
          :key="line.key"
          :d="line.d"
          fill="none"
          :stroke-width="line.highlighted ? 2 : 1.25"
          :stroke-dasharray="line.usage ? '5 4' : undefined"
          :marker-end="`url(#${markerId})`"
          :class="line.highlighted ? 'text-primary' : 'text-muted-foreground/50'"
          stroke="currentColor"
        />
      </svg>
      <section class="relative space-y-3" aria-label="Workspace dependency map">
        <div
          class="topology-columns relative grid gap-10"
          :class="columns.length === 3 ? 'grid-cols-3' : 'grid-cols-2'"
        >
          <section
            v-for="{ title, column, icon } in columns"
            :key="title"
            class="min-w-0 space-y-2"
            :aria-label="title"
          >
            <h4 class="mb-3 flex items-center gap-2 text-xs font-semibold text-muted-foreground">
              <component :is="icon" class="size-3.5" />{{ title
              }}<span class="ml-auto tabular-nums">{{
                visible.filter((n) => displayColumn(n) === column).length
              }}</span>
            </h4>
            <Button
              v-for="node in visible.filter((n) => displayColumn(n) === column)"
              :key="node.key"
              variant="outline"
              :data-node-key="node.key"
              :aria-label="`Inspect ${node.label}`"
              :aria-pressed="selected === node.key"
              class="topology-node h-auto w-full min-w-0 justify-start rounded-lg bg-background shadow-sm px-2.5 py-2 text-left whitespace-normal"
              :class="{
                'border-primary ring-2 ring-primary/20': selected === node.key,
                'border-primary/50 bg-primary/5': selectedPath.has(node.key),
                'opacity-50': selected && !selectedPath.has(node.key),
                'ring-1 ring-primary': matches.some((n) => n.key === node.key),
              }"
              @click="select(node)"
            >
              <RunnerTopologyNodeCard
                :node="node"
                :icon="icon"
                :recent="observationRecent(node)"
                :vm-metrics="vmMetrics"
                :metrics-timestamp="metricsTimestamp"
                :relations="relationsOf(node)"
              />
            </Button>
            <p
              v-if="!visible.some((n) => displayColumn(n) === column)"
              class="text-xs text-muted-foreground"
            >
              None in this view
            </p>
          </section>
        </div>
      </section>
      <p v-if="!graph.nodes.length" role="status" class="pt-3 text-sm text-muted-foreground">
        No dependency inventory available.
      </p>
    </div>
    <div
      class="flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground"
    >
      <p class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span>→ Consumer to dependency</span><span>━ Confirmed physical</span
        ><span>┄ Uses image · domain / transitive only</span>
      </p>
      <span>{{ visible.length }} / {{ graph.nodes.length }} nodes</span>
    </div>
    <Button
      v-if="showAll || visible.length < eligible.length"
      variant="ghost"
      size="sm"
      @click="showAll = !showAll"
      >{{ showAll ? 'Show compact preview' : `Show all ${eligible.length} nodes` }}</Button
    >
    <ul class="sr-only" aria-label="Dependency relationships">
      <li v-for="edge in visibleEdges" :key="JSON.stringify(edge)">
        {{ nodeLabel(edge.from) }} → {{ nodeLabel(edge.to) }} ·
        {{
          edge.kind === 'physical'
            ? 'Confirmed physical dependency'
            : 'Uses image (domain relation, not a confirmed physical edge)'
        }}
      </li>
    </ul>
  </div>
</template>

<style scoped>
.dependency-map {
  container-type: inline-size;
}
@container (max-width: 640px) {
  .topology-columns {
    grid-template-columns: minmax(0, 1fr);
    gap: 1rem;
  }
  .topology-lines {
    display: none;
  }
  .topology-node {
    overflow-wrap: anywhere;
  }
}
</style>
