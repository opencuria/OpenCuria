<script setup lang="ts">
/** Header of a collapsible plugin entry: toggle, kind icon, title, summary or first error, remove. */
import type { Component } from 'vue'
import { ChevronRight, Trash2 } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { CollapsibleTrigger } from '@/components/ui/collapsible'

defineProps<{
  icon: Component
  title: string
  /** Shown next to the title while collapsed. */
  summary: string
  /** Commands and URLs read better in monospace. */
  monoSummary?: boolean
  open: boolean
  errors: string[]
  removeTestId: string
  disabled: boolean
}>()

const emit = defineEmits<{ remove: [] }>()
</script>

<template>
  <div class="flex items-center gap-2 px-3 py-2">
    <CollapsibleTrigger
      class="flex min-w-0 flex-1 items-center gap-2 rounded-md py-1 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      <ChevronRight
        :size="15"
        class="shrink-0 text-muted-foreground transition-transform"
        :class="open ? 'rotate-90' : undefined"
      />
      <component :is="icon" :size="15" class="shrink-0 text-muted-foreground" />
      <span class="min-w-0 truncate text-sm font-medium">{{ title }}</span>
      <span
        v-if="!open && summary"
        class="hidden min-w-0 flex-1 truncate text-xs text-muted-foreground sm:block"
        :class="monoSummary ? 'font-mono' : undefined"
        >{{ summary }}</span
      >
      <span v-if="!open && errors.length" class="ml-auto shrink-0 text-xs text-destructive">{{
        errors[0]
      }}</span>
    </CollapsibleTrigger>
    <Button
      size="icon-sm"
      variant="ghost"
      type="button"
      class="text-muted-foreground hover:text-destructive"
      :aria-label="`Remove ${title}`"
      :data-testid="removeTestId"
      :disabled="disabled"
      @click="emit('remove')"
      ><Trash2
    /></Button>
  </div>
</template>
