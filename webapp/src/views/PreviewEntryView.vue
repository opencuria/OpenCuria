<script setup lang="ts">
/**
 * PreviewEntryView — logs this browser into a web preview and goes back there.
 *
 * A preview opened without its login (a bookmark, an expired cookie) sends the
 * browser here with the page it wanted. The server issues a single-use entry
 * URL on the preview's own origin, never one this page puts together, so the
 * way back cannot lead anywhere else.
 */
import { onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { RouterLink } from 'vue-router'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { previewEntry } from '@/services/previews.api'
import { errorMessage } from '@opencuria/client/failures'

const route = useRoute()
const error = ref('')

onMounted(async () => {
  const key = typeof route.params['key'] === 'string' ? route.params['key'] : ''
  const path = typeof route.query['path'] === 'string' ? route.query['path'] : '/'
  try {
    const entry = await previewEntry(key, path)
    window.location.replace(entry.url)
  } catch (failure: unknown) {
    error.value = errorMessage(failure, 'The preview could not be opened.')
  }
})
</script>

<template>
  <main class="flex min-h-screen flex-col items-center justify-center gap-4 p-6 text-center">
    <template v-if="error">
      <p class="text-sm text-destructive" data-testid="preview-entry-error">{{ error }}</p>
      <RouterLink to="/" class="text-sm underline">Back to OpenCuria</RouterLink>
    </template>
    <template v-else>
      <LoadingSpinner :size="24" />
      <p class="text-sm text-muted-foreground">Opening the preview…</p>
    </template>
  </main>
</template>
