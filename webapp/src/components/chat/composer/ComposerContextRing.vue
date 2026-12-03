<script setup lang="ts">
/** Context window usage ring of the chat composer; toggles the context sheet. */
import { computed } from 'vue'
import { Button } from '@/components/ui/button'

const props = defineProps<{
  /** Rounded usage of the context window, 0 when unknown. */
  percent: number
  /** Whether the context window size is known. */
  known: boolean
  open?: boolean
}>()

const emit = defineEmits<{ toggle: [] }>()

const RADIUS = 6
const circumference = 2 * Math.PI * RADIUS
const offset = computed(() => circumference * (1 - Math.min(100, Math.max(0, props.percent)) / 100))
const label = computed(() =>
  props.known ? `Context usage ${String(props.percent)}%` : 'Context usage unknown',
)
</script>

<template>
  <Button
    type="button"
    variant="ghost"
    size="icon"
    class="h-8 w-8 text-muted-foreground hover:text-foreground"
    :class="open ? 'text-foreground' : ''"
    :title="label"
    :aria-label="label"
    data-testid="composer-context-usage"
    @click="emit('toggle')"
  >
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" class="shrink-0">
      <circle
        cx="8"
        cy="8"
        :r="RADIUS"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        class="text-muted-foreground/30"
      />
      <circle
        cx="8"
        cy="8"
        :r="RADIUS"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        class="text-primary"
        :stroke-dasharray="circumference"
        :stroke-dashoffset="offset"
        transform="rotate(-90 8 8)"
      />
    </svg>
  </Button>
</template>
