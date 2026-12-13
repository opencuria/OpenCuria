<script setup lang="ts">
/** A settings tab while it loads or failed to load; its content otherwise. */
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'

defineProps<{
  loading: boolean
  error: string | null
}>()
</script>

<template>
  <div v-if="loading" class="flex justify-center py-12">
    <LoadingSpinner :size="24" />
  </div>
  <div
    v-else-if="error"
    class="rounded-md border border-destructive/30 bg-destructive/10 px-4 py-3 text-sm text-destructive"
  >
    {{ error }}
  </div>
  <slot v-else />
</template>
