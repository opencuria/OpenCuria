<script setup lang="ts">
/** Heading of a plugin editor section; the default slot holds its add buttons. */
defineProps<{
  title: string
  description: string
}>()
</script>

<template>
  <div class="flex items-end justify-between gap-3">
    <div class="space-y-0.5">
      <h3 class="text-sm font-semibold">{{ title }}</h3>
      <p class="text-xs text-muted-foreground">{{ description }}</p>
    </div>
    <div class="flex gap-2">
      <slot />
    </div>
  </div>
</template>
