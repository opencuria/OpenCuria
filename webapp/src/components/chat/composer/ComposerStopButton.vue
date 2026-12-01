<script setup lang="ts">
/** Stops the running turn: the primary round action, or a compact ghost one beside Send. */
import { computed } from 'vue'
import { Loader2, Square } from '@lucide/vue'
import { Button } from '@/components/ui/button'

const props = defineProps<{
  canStop: boolean
  stopping?: boolean
  ghost?: boolean
}>()

const emit = defineEmits<{ stop: [] }>()

const title = computed(() => (props.stopping ? 'Stopping…' : 'Stop current run'))
const tone = computed(() => {
  if (props.ghost) return 'text-muted-foreground hover:text-foreground'
  return [
    'rounded-full transition-all',
    props.canStop
      ? 'bg-primary text-primary-foreground hover:bg-primary/90'
      : 'bg-muted text-muted-foreground',
  ]
})
</script>

<template>
  <Button
    type="button"
    :variant="ghost ? 'ghost' : undefined"
    size="icon"
    class="h-8 w-8 shrink-0"
    :class="tone"
    :disabled="!canStop"
    :title="title"
    :aria-label="title"
    :aria-busy="stopping"
    data-testid="composer-stop"
    @click="emit('stop')"
  >
    <Loader2 v-if="stopping" :size="14" class="animate-spin" />
    <Square v-else :size="14" />
  </Button>
</template>
