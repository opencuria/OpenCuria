<script setup lang="ts">
/** A plugin's on/off row in the workspace selection. */
import { AlertCircle, Puzzle } from '@lucide/vue'
import type { Plugin } from '@opencuria/chat-core/plugins'

defineProps<{
  plugin: Plugin
  enabled: boolean
  /** Still offered in this organization; an unavailable plugin must be removed to save. */
  available: boolean
  /** A required credential is neither fixed nor attached. */
  needsCredential: boolean
  detail: string
  disabled: boolean
}>()

const emit = defineEmits<{ toggle: [] }>()
</script>

<template>
  <button
    type="button"
    class="flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring disabled:opacity-60"
    :disabled="disabled"
    :aria-pressed="enabled"
    @click="emit('toggle')"
  >
    <span
      class="flex size-8 shrink-0 items-center justify-center rounded-lg transition-colors"
      :class="enabled ? 'bg-primary/10 text-primary' : 'bg-muted text-muted-foreground'"
      aria-hidden="true"
      ><Puzzle :size="16"
    /></span>
    <span class="min-w-0 flex-1">
      <span class="block truncate text-sm font-medium text-foreground">{{ plugin.name }}</span>
      <span v-if="!available" class="block truncate text-xs text-destructive"
        >Unavailable · remove to save</span
      >
      <span
        v-else-if="enabled && needsCredential"
        class="flex items-center gap-1 text-xs font-medium text-destructive"
        ><AlertCircle :size="12" class="shrink-0" aria-hidden="true" />Needs a credential</span
      >
      <span v-else-if="detail" class="block truncate text-xs text-muted-foreground">{{
        detail
      }}</span>
    </span>
    <span
      class="relative inline-flex h-[18.4px] w-8 shrink-0 items-center rounded-full border border-transparent transition-colors"
      :class="enabled ? 'bg-primary' : 'bg-input dark:bg-input/80'"
      aria-hidden="true"
      ><span
        class="block size-4 rounded-full shadow-sm transition-transform"
        :class="
          enabled
            ? 'translate-x-[calc(100%-2px)] bg-background dark:bg-primary-foreground'
            : 'translate-x-0 bg-background dark:bg-foreground'
        "
    /></span>
  </button>
</template>
