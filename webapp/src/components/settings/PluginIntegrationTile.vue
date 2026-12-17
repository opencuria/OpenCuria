<script setup lang="ts">
/** One catalog integration as a tile: logo, name, availability and description. */
import { Badge } from '@/components/ui/badge'
import type { Plugin } from '@opencuria/chat-core/plugins'
import PluginIcon from './PluginIcon.vue'

defineProps<{
  plugin: Plugin
  /** Availability hint for admins ("Not released"), or ''. */
  note: string
}>()

const emit = defineEmits<{ open: [plugin: Plugin] }>()
</script>

<template>
  <button
    type="button"
    class="flex min-w-0 items-start gap-3 rounded-lg border border-border bg-card p-3 text-left transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    :data-testid="`plugin-open-${plugin.id}`"
    @click="emit('open', plugin)"
  >
    <PluginIcon :plugin="plugin" size="lg" />
    <span class="min-w-0 flex-1 space-y-1">
      <span class="flex min-w-0 items-center gap-2">
        <span class="truncate text-sm font-medium">{{ plugin.name }}</span>
        <Badge v-if="note" variant="outline" class="ml-auto shrink-0">{{ note }}</Badge>
      </span>
      <span v-if="plugin.description" class="line-clamp-2 text-xs text-muted-foreground">{{
        plugin.description
      }}</span>
    </span>
  </button>
</template>
