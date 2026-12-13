<script setup lang="ts">
/** The settings row that opens "Plugins & Credentials", with the selection summary. */
import { AlertCircle, ChevronRight, Puzzle } from '@lucide/vue'
import type { WorkspaceSelectionSummary } from '@opencuria/chat-core/workspaceConfiguration'

defineProps<{
  /** Null while plugins and credentials load. */
  summary: WorkspaceSelectionSummary | null
  disabled: boolean
}>()

const emit = defineEmits<{ open: [] }>()
</script>

<template>
  <button
    type="button"
    class="group flex w-full items-center gap-3 rounded-xl border border-border px-3.5 py-3 text-left transition-colors hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60"
    :class="summary?.issue ? 'border-destructive/40 bg-destructive/5' : ''"
    :disabled="disabled"
    data-testid="edit-workspace-access"
    @click="emit('open')"
  >
    <span
      class="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary"
      aria-hidden="true"
      ><Puzzle :size="17"
    /></span>
    <span class="min-w-0 flex-1">
      <span class="block text-sm font-medium text-foreground">Plugins & Credentials</span>
      <span v-if="summary?.issue" class="flex items-center gap-1 text-xs text-destructive"
        ><AlertCircle :size="12" class="shrink-0" aria-hidden="true" />{{ summary.issue }}</span
      >
      <span v-else class="block truncate text-xs text-muted-foreground">{{
        summary?.text ?? 'Loading…'
      }}</span>
    </span>
    <ChevronRight
      :size="16"
      class="shrink-0 text-muted-foreground transition-transform group-hover:translate-x-0.5"
      aria-hidden="true"
    />
  </button>
</template>
