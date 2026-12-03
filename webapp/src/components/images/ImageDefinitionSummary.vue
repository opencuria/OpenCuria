<!-- Name, status and facts of an image definition, as shown in its row. -->
<script setup lang="ts">
import { computed } from 'vue'
import type { ImageDefinition } from '@opencuria/client/types/images'
import ImageStatusBadge from './ImageStatusBadge.vue'
import { getDefinitionStatus } from '@opencuria/chat-core/imageDefinitionLifecycle'

const props = defineProps<{ definition: ImageDefinition }>()

/** "Standard · ubuntu:24.04 · Python tools". */
const meta = computed(() =>
  [
    props.definition.is_standard ? 'Standard' : '',
    props.definition.base_distro,
    props.definition.description,
  ]
    .filter(Boolean)
    .join(' · '),
)
</script>

<template>
  <span class="min-w-0 space-y-0.5">
    <span class="flex flex-wrap items-center gap-x-2 gap-y-1">
      <span class="truncate text-sm font-medium text-foreground">
        {{ definition.name }}
      </span>
      <ImageStatusBadge :status="getDefinitionStatus(definition)" />
    </span>
    <span class="block truncate text-xs text-muted-foreground">
      {{ meta }}
    </span>
  </span>
</template>
