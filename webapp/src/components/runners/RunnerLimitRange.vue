<script setup lang="ts">
/** Minimum, default and maximum of one per-workspace resource. */
import RunnerLimitSlider from './RunnerLimitSlider.vue'

defineProps<{
  title: string
  /** Smallest allowed minimum and the slider step. */
  step: number
  /** Largest allowed maximum. */
  ceiling: number
  disabled: boolean
}>()

const min = defineModel<number>('min', { required: true })
const standard = defineModel<number>('standard', { required: true })
const max = defineModel<number>('max', { required: true })
</script>

<template>
  <div class="space-y-2 rounded-sm border border-border bg-background p-3">
    <p class="text-sm font-medium text-foreground">{{ title }}</p>
    <RunnerLimitSlider
      v-model="min"
      label="Min"
      :min="step"
      :max="Math.max(step, max)"
      :step="step"
      :disabled="disabled"
    />
    <RunnerLimitSlider
      v-model="standard"
      label="Default"
      :min="min"
      :max="max"
      :step="step"
      :disabled="disabled"
    />
    <RunnerLimitSlider
      v-model="max"
      label="Max"
      :min="Math.max(step, min)"
      :max="ceiling"
      :step="step"
      :disabled="disabled"
    />
  </div>
</template>
