<script setup lang="ts">
/** One QEMU resource of a new workspace: slider, number field and the runner's bounds. */
defineProps<{
  label: string
  min: number
  max: number
  step: number
}>()

const value = defineModel<number>({ required: true })
</script>

<template>
  <div>
    <label class="text-sm font-medium text-muted-foreground mb-1 block">{{ label }}</label>
    <input
      v-model.number="value"
      type="range"
      class="w-full accent-primary"
      :min="min"
      :max="max"
      :step="step"
    />
    <input
      v-model.number="value"
      type="number"
      class="mt-1 w-full rounded border border-border bg-background px-1.5 py-0.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary"
      :min="min"
      :max="max"
      :step="step"
    />
    <div class="flex justify-between text-xs text-muted-foreground mt-1">
      <span>{{ min }}</span>
      <span>{{ max }}</span>
    </div>
  </div>
</template>
