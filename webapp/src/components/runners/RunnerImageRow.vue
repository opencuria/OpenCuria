<script setup lang="ts">
/** One image version in the runner inventory; pressing it opens the inspector. */
import { computed } from 'vue'
import { Camera, Layers } from '@lucide/vue'
import { formatStorageBytes } from '@opencuria/chat-core/workspaceDisk'
import type { RunnerStorageGeneration } from '@opencuria/client/types/runners'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  generationLabel,
  runnerStateClass,
  runnerStateLabel,
  storageVersionTitle,
} from '@/lib/runnerPresentation'

const props = defineProps<{
  image: RunnerStorageGeneration
  pressed: boolean
}>()

const emit = defineEmits<{ select: [image: RunnerStorageGeneration] }>()

const captured = computed(() => props.image.origin_type === 'workspace_capture')
const source = computed(() => {
  const label = captured.value ? props.image.owner_label : props.image.definition_name
  if (label) return label
  return captured.value ? 'Capture' : 'Unknown definition'
})
</script>

<template>
  <Button
    variant="ghost"
    class="h-auto w-full min-w-0 justify-start gap-3 rounded-none px-4 py-3 text-left whitespace-normal"
    :aria-label="`Inspect image ${image.name}`"
    :aria-pressed="pressed"
    @click="emit('select', image)"
  >
    <component :is="captured ? Camera : Layers" class="size-4 shrink-0 text-muted-foreground" />
    <span class="min-w-0 flex-1"
      ><span class="block truncate text-sm font-medium">{{ storageVersionTitle(image) }}</span
      ><span class="mt-1 block text-xs text-muted-foreground"> {{ source }}</span
      ><span v-if="image.message" class="mt-0.5 block truncate text-xs text-muted-foreground">{{
        image.message
      }}</span></span
    >
    <span class="hidden shrink-0 text-right text-xs text-muted-foreground sm:block"
      ><span class="block tabular-nums">{{ formatStorageBytes(image.size_bytes) }}</span
      ><span>{{ image.dependencies.length }} dependents</span></span
    >
    <span class="flex shrink-0 flex-col items-end gap-1"
      ><Badge variant="secondary" class="text-[10px]">{{ generationLabel(image) }}</Badge
      ><Badge variant="outline" class="text-[10px]" :class="runnerStateClass(image.status)">{{
        runnerStateLabel(image.status)
      }}</Badge></span
    >
  </Button>
</template>
