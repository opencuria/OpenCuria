<script setup lang="ts">
/** One agent's settings row: its name and hint, and the model picker in the slot. */
import { Label } from '@/components/ui/label'

defineProps<{
  agent: string
  name: string
  hint: string
}>()
</script>

<template>
  <div
    :data-testid="`agent-row-${agent}`"
    class="flex flex-col gap-2 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:gap-4"
  >
    <div class="min-w-0 space-y-1">
      <Label :for="`agent-model-${agent}`" class="block text-sm font-medium">
        {{ name }}
      </Label>
      <p class="text-sm text-muted-foreground">{{ hint }}</p>
    </div>
    <div class="w-full shrink-0 sm:w-80">
      <slot />
    </div>
  </div>
</template>
