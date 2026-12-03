<script setup lang="ts">
/** Validation messages under a form section; nothing when there are none. */
defineProps<{ errors: string[] }>()
</script>

<template>
  <ul v-if="errors.length" class="space-y-0.5 text-xs text-destructive">
    <li v-for="error in errors" :key="error">{{ error }}</li>
  </ul>
</template>
