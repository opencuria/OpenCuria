<script setup lang="ts">
/** One quiet line at the edge of a view that waits for something, such as its connection. */
import LoadingSpinner from './LoadingSpinner.vue'

defineProps<{
  /** What the view waits for; empty when nothing is to be said. */
  text: string
}>()
</script>

<template>
  <!-- Always there, so that a screen reader follows its text. -->
  <div class="shrink-0 px-3 text-xs text-muted-foreground" role="status">
    <span v-if="text" class="flex h-6 items-center gap-1.5" data-testid="progress-hint">
      <LoadingSpinner :size="12" />
      {{ text }}
    </span>
  </div>
</template>
