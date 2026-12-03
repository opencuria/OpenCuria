<script setup lang="ts">
/** How trustworthy the runner inventory is, with each runtime's scan details. */
import { ChevronDown } from '@lucide/vue'
import type { RunnerStorageRuntime } from '@opencuria/client/types/runners'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'

defineProps<{
  state: string
  uncertain: boolean
  snapshotId: number | null | undefined
  runtimes: RunnerStorageRuntime[]
}>()

function managedCount(runtime: RunnerStorageRuntime, measured: boolean): number {
  return runtime.resources.filter(
    (resource) => resource.managed && (resource.logical_bytes != null) === measured,
  ).length
}
</script>

<template>
  <Collapsible class="rounded-lg border border-border px-3">
    <CollapsibleTrigger as-child
      ><Button variant="ghost" class="h-auto w-full justify-between rounded-none px-0 py-3 text-xs"
        ><span :class="uncertain ? 'text-warning' : 'text-muted-foreground'">{{ state }}</span
        ><ChevronDown /></Button
    ></CollapsibleTrigger>
    <CollapsibleContent class="space-y-3 pb-3 text-xs text-muted-foreground">
      <p>
        Snapshot {{ snapshotId ?? 'Unknown' }} · Lifecycle intent and observed state are
        independent. Partial or stale inventory cannot prove absence.
      </p>
      <div v-for="(runtime, index) in runtimes" :key="index" class="space-y-1">
        <p class="font-medium">
          {{ runtime.fresh ? 'Recent confirmed inventory' : 'Stale / unknown inventory' }}
        </p>
        <p class="break-words">
          Collected {{ runtime.collected_at || 'Unknown' }} · Received
          {{ runtime.received_at || 'Unknown' }}
        </p>
        <p>
          Latest scan
          {{ runtime.diagnostics?.complete ? 'complete' : 'partial / unavailable' }} · Foreign
          resources: {{ runtime.diagnostics?.foreign_resource_count ?? 'Unknown' }}
        </p>
        <p>
          Managed logical sizes: {{ managedCount(runtime, true) }} measured ·
          {{ managedCount(runtime, false) }} unknown
        </p>
        <p
          v-for="message in runtime.diagnostics?.errors"
          :key="message"
          role="alert"
          class="text-destructive"
        >
          {{ message }}
        </p>
      </div>
      <p>Image sizes are not filesystem usage. Logical / shared sizes are not summed.</p>
    </CollapsibleContent>
  </Collapsible>
</template>
