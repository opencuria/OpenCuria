<script setup lang="ts">
/** Physical resources of the runner inventory, collapsed unless a search is active. */
import { ChevronDown, HardDrive, Monitor } from '@lucide/vue'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import type { RunnerTopologyNode } from '@/lib/runnerTopology'

defineProps<{
  nodes: RunnerTopologyNode[]
  defaultOpen: boolean
}>()

const emit = defineEmits<{ select: [node: RunnerTopologyNode] }>()
</script>

<template>
  <Collapsible :default-open="defaultOpen">
    <CollapsibleTrigger as-child
      ><Button variant="outline" size="sm"
        ><HardDrive />Physical resources · {{ nodes.length }}<ChevronDown /></Button
    ></CollapsibleTrigger>
    <CollapsibleContent class="pt-3">
      <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
        <Button
          v-for="node in nodes"
          :key="node.key"
          variant="ghost"
          class="h-auto w-full min-w-0 justify-start gap-3 rounded-none px-3 py-3 text-left whitespace-normal"
          :aria-label="`Inspect resource ${node.label}`"
          @click="emit('select', node)"
        >
          <component
            :is="node.column === 0 ? Monitor : HardDrive"
            class="size-4 shrink-0 text-muted-foreground"
          /><span class="min-w-0 flex-1"
            ><span class="block truncate text-xs font-medium">{{ node.label }}</span
            ><span class="block text-[11px] text-muted-foreground"
              >{{ node.resource?.kind }} ·
              {{ node.resource?.managed ? 'Managed' : 'Unmanaged / unknown' }}</span
            ></span
          ><span class="shrink-0 text-xs tabular-nums text-muted-foreground">{{
            formatStorageBytes(node.resource?.allocated_bytes)
          }}</span
          ><Badge variant="outline" class="text-[10px]">{{ node.resource?.state }}</Badge>
        </Button>
      </div>
    </CollapsibleContent>
  </Collapsible>
</template>
