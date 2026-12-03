<script setup lang="ts">
/** An optional runner-wide total with the host's capacity marked on its scale. */
import { computed } from 'vue'
import { Checkbox } from '@/components/ui/checkbox'

const props = defineProps<{
  title: string
  note?: string | undefined
  /** Smallest total and the slider step. */
  step: number
  sliderMax: number
  /** Host capacity, when the runner reports it. */
  host: number | null
  disabled: boolean
}>()

const total = defineModel<number>('total', { required: true })
const unlimited = defineModel<boolean>('unlimited', { required: true })

const marker = computed(() => {
  if (!props.host || props.sliderMax <= 0) return '0%'
  return `${String(Math.min(100, (props.host / props.sliderMax) * 100))}%`
})
</script>

<template>
  <div class="space-y-2 rounded-sm border border-border bg-background p-3">
    <div class="flex items-center justify-between">
      <p class="text-sm text-foreground">{{ title }}</p>
      <label class="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
        <Checkbox v-model="unlimited" :disabled="disabled" />
        Unlimited
      </label>
    </div>
    <p v-if="note" class="text-xs text-muted-foreground">{{ note }}</p>
    <template v-if="!unlimited">
      <div class="flex items-center gap-2">
        <input
          v-model.number="total"
          :disabled="disabled"
          type="range"
          class="w-full accent-primary"
          :min="step"
          :max="sliderMax"
          :step="step"
        />
        <input
          v-model.number="total"
          :disabled="disabled"
          type="number"
          class="w-18 shrink-0 rounded border border-border bg-background px-1.5 py-0.5 text-xs font-mono text-foreground focus:outline-none focus:border-primary"
          :min="step"
          :max="sliderMax"
          :step="step"
        />
      </div>
      <div class="relative h-2 rounded bg-muted">
        <div
          v-if="host"
          class="absolute top-0 bottom-0 w-px bg-primary"
          :style="{ left: marker }"
        />
      </div>
      <div class="flex justify-between text-[11px]">
        <span class="text-muted-foreground">{{ step }}</span>
        <span v-if="host" class="text-primary">host {{ host }}</span>
        <span class="text-muted-foreground">{{ sliderMax }}</span>
      </div>
    </template>
  </div>
</template>
