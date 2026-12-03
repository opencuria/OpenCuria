<script setup lang="ts">
/** One labelled limit: a slider and a number field bound to the same value. */
defineProps<{
  label: string
  min: number
  max: number
  step: number
  disabled: boolean
}>()

const value = defineModel<number>({ required: true })
</script>

<template>
  <div class="grid grid-cols-[3.5rem_1fr_4.5rem] items-center gap-2">
    <span class="text-xs text-muted-foreground">{{ label }}</span>
    <input
      v-model.number="value"
      :disabled="disabled"
      type="range"
      class="w-full accent-primary"
      :min="min"
      :max="max"
      :step="step"
    />
    <input
      v-model.number="value"
      :disabled="disabled"
      type="number"
      class="w-full rounded border border-border bg-background px-1.5 py-0.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary"
      :min="min"
      :max="max"
      :step="step"
    />
  </div>
</template>
