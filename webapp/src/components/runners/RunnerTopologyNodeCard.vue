<script setup lang="ts">
/** The text of one dependency map node: kind, observed state, sizes, VM sample, relations. */
import { computed } from 'vue'
import type { Component } from 'vue'
import { ArrowRight } from '@lucide/vue'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import type { VmSystemMetrics } from '@opencuria/client/types/runners'
import { runnerStateLabel } from '@/lib/runnerPresentation'
import type { RunnerTopologyNode } from '@/lib/runnerTopology'
import {
  nodeLifecycle,
  nodeMismatch,
  nodeObserved,
  nodeSemantic,
  observedDotClass,
  vmSample,
} from './topologyNodeView'

/** An outgoing edge as the narrow layout lists it. */
export interface NodeRelation {
  to: string
  usage: boolean
  label: string
}

const props = defineProps<{
  node: RunnerTopologyNode
  icon: Component
  /** The runner reported this resource recently. */
  recent: boolean
  vmMetrics?: Record<string, VmSystemMetrics> | undefined
  metricsTimestamp?: string | undefined
  relations: NodeRelation[]
}>()

const semantic = computed(() => nodeSemantic(props.node))
const observed = computed(() => nodeObserved(props.node))
const lifecycle = computed(() => nodeLifecycle(props.node))
const sample = computed(() => vmSample(props.node, props.vmMetrics))
const imageSize = computed(() => {
  const size = props.node.generation?.size_bytes
  return size != null && size !== props.node.resource?.allocated_bytes ? size : null
})
</script>

<template>
  <span class="block w-full min-w-0 space-y-0.5 leading-tight">
    <span class="flex min-w-0 items-center gap-1.5 text-xs font-medium">
      <component :is="icon" class="size-3.5 shrink-0 text-muted-foreground" />
      <span class="truncate">{{ node.label }}</span>
    </span>
    <span class="flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground">
      <span
        class="truncate"
        :title="node.generation && !node.resource ? 'No physical resource confirmed' : semantic"
        >{{ semantic }}</span
      >
      <span
        class="ml-auto flex shrink-0 items-center gap-1"
        :title="`${recent ? 'Observed' : 'Last confirmed observed state'}: ${runnerStateLabel(observed)}`"
      >
        <span class="size-1.5 rounded-full" :class="observedDotClass(observed, recent)" />
        <span><span class="sr-only">Observed: </span>{{ runnerStateLabel(observed) }}</span>
      </span>
    </span>
    <span
      v-if="nodeMismatch(node)"
      class="block truncate text-[11px] text-muted-foreground"
      :title="`Lifecycle: ${lifecycle} · Observed: ${observed}`"
      >Lifecycle {{ runnerStateLabel(lifecycle) }} · Observed {{ runnerStateLabel(observed) }}</span
    >
    <span class="flex flex-wrap justify-between gap-x-2 text-[11px] text-muted-foreground">
      <span v-if="!node.storage && node.resource?.allocated_bytes != null"
        >{{ formatStorageBytes(node.resource.allocated_bytes) }} allocated</span
      >
      <span v-if="imageSize !== null"
        >{{ formatStorageBytes(imageSize) }} image ({{ node.generation?.size_source }})</span
      >
    </span>
    <span
      v-if="sample"
      class="block text-[11px] text-muted-foreground"
      :title="metricsTimestamp ? `VM sample: ${metricsTimestamp}` : 'Latest VM sample'"
      >VM CPU {{ sample.cpu_usage_percent.toFixed(0) }}% · RAM
      {{ formatStorageBytes(sample.ram_used_bytes) }} /
      {{ formatStorageBytes(sample.ram_total_bytes) }}</span
    >
    <template v-if="node.storage">
      <span class="block text-[11px] text-muted-foreground">
        Used {{ formatStorageBytes(node.storage.allocatedBytes)
        }}<template v-if="node.storage.unknownCount">
          · partial ({{ node.storage.unknownCount }} unknown)</template
        >
      </span>
      <span class="block text-[11px] text-muted-foreground"
        >Disk capacity {{ formatStorageBytes(node.storage.virtualBytes) }}</span
      >
    </template>
    <span class="mobile-relations space-y-1 pt-1 text-[11px] text-muted-foreground"
      ><span v-for="relation in relations" :key="relation.to" class="flex items-start gap-1"
        ><ArrowRight class="mt-0.5 size-3 shrink-0" /><span class="break-words"
          >{{ relation.usage ? 'Uses image (domain)' : 'Depends on' }}: {{ relation.label }}</span
        ></span
      ></span
    >
  </span>
</template>

<style scoped>
.mobile-relations {
  display: none;
}
/* The dependency map is the container; narrow maps list relations as text. */
@container (max-width: 640px) {
  .mobile-relations {
    display: block;
  }
}
</style>
