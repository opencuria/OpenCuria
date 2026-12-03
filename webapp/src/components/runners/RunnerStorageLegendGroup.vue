<script setup lang="ts">
/** One storage legend entry; image groups expand into the image and its workspaces. */
import { ChevronDown, Image, Monitor } from '@lucide/vue'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import type { StorageSlice } from '@/lib/runnerStorageChart'
import { sliceBytes, slicePercent, type StorageLegendGroup } from './storageSliceText'

defineProps<{
  group: StorageLegendGroup
  /** Measured filesystem capacity the shares refer to. */
  capacity: number
  selectedKey: string | null
}>()

const emit = defineEmits<{ select: [slice: StorageSlice] }>()
</script>

<template>
  <Collapsible
    class="py-1"
    :default-open="!!group.children.some((child) => child.key === selectedKey)"
  >
    <CollapsibleTrigger v-if="group.children.length" as-child>
      <Button
        variant="ghost"
        class="h-auto min-h-10 w-full min-w-0 justify-start gap-2 px-2 py-2 text-left whitespace-normal"
      >
        <span class="size-2.5 shrink-0 rounded-full" :style="{ background: group.color }" />
        <span class="min-w-0 flex-1"
          ><span class="block break-words text-xs font-medium">{{ group.label }}</span
          ><span class="block text-[11px] text-muted-foreground font-normal"
            >Image +
            {{ group.children.filter((child) => child.node?.workspace).length }}
            workspaces</span
          ></span
        >
        <span class="shrink-0 text-right text-xs tabular-nums"
          ><span class="block">{{ sliceBytes(group) }}</span
          ><span class="text-[11px] text-muted-foreground">{{
            group.children.some((child) => child.unknown)
              ? 'Partial'
              : slicePercent(group.bytes, capacity)
          }}</span></span
        >
        <ChevronDown class="size-3.5 shrink-0 text-muted-foreground" />
      </Button>
    </CollapsibleTrigger>
    <div
      v-else
      class="flex min-h-10 min-w-0 items-center gap-2 px-2 py-2"
      :title="group.description"
    >
      <span
        class="size-2.5 shrink-0 rounded-full border border-border"
        :style="{ background: group.color }"
      />
      <span class="min-w-0 flex-1 text-xs font-medium">{{ group.label }}</span>
      <span class="shrink-0 text-right text-xs tabular-nums"
        ><span class="block">{{ formatStorageBytes(group.bytes) }}</span
        ><span class="text-[11px] text-muted-foreground">{{
          slicePercent(group.bytes, capacity)
        }}</span></span
      >
    </div>
    <CollapsibleContent v-if="group.children.length" class="pb-2 pl-4">
      <Button
        v-for="child in group.children"
        :key="child.key"
        variant="ghost"
        class="h-auto min-h-9 w-full min-w-0 justify-start gap-2 px-2 py-2 text-left whitespace-normal"
        :aria-label="`Inspect storage ${child.label}`"
        :aria-pressed="selectedKey === child.key"
        :class="selectedKey === child.key ? 'bg-accent' : ''"
        @click="emit('select', child)"
      >
        <component
          :is="child.node?.workspace ? Monitor : Image"
          class="size-3.5 shrink-0 text-muted-foreground"
        />
        <span class="min-w-0 flex-1 break-words text-xs">{{
          child.node?.workspace ? child.label : 'Image itself'
        }}</span>
        <span class="shrink-0 text-xs text-muted-foreground tabular-nums">{{
          sliceBytes(child)
        }}</span>
      </Button>
    </CollapsibleContent>
  </Collapsible>
</template>
