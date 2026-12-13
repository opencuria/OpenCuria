<script setup lang="ts">
/** One plugin in the catalog: name, availability, description and contents. */
import { ChevronRight, Puzzle } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { pluginContents, type Plugin } from '@opencuria/chat-core/plugins'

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
    class="flex w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
    :data-testid="`plugin-open-${plugin.id}`"
    @click="emit('open', plugin)"
  >
    <span
      class="flex size-9 shrink-0 items-center justify-center rounded-md bg-muted text-muted-foreground"
      ><Puzzle :size="17"
    /></span>
    <span class="min-w-0 flex-1">
      <span class="flex items-center gap-2">
        <span class="truncate text-sm font-medium">{{ plugin.name }}</span>
        <Badge v-if="note" variant="outline">{{ note }}</Badge>
      </span>
      <span v-if="plugin.description" class="mt-0.5 block truncate text-xs text-muted-foreground">{{
        plugin.description
      }}</span>
    </span>
    <span class="hidden shrink-0 text-xs text-muted-foreground sm:block">{{
      pluginContents(plugin) || 'Empty'
    }}</span>
    <ChevronRight :size="15" class="shrink-0 text-muted-foreground" />
  </button>
</template>
