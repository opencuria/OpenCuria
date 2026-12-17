<script setup lang="ts">
/**
 * Search the official MCP Registry and fill the editor with an entry. The
 * registry is an open index, not a curated list: what it fills in is not
 * reviewed, so the user checks it before saving.
 */
import { onUnmounted, ref, watch } from 'vue'
import { Search } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import { importFromRegistry, searchRegistry } from '@/services/plugins.api'
import type { RegistryImport, RegistryServer } from '@opencuria/chat-core/plugins'

const emit = defineEmits<{ imported: [entry: RegistryImport]; cancel: [] }>()

const query = ref('')
const results = ref<RegistryServer[]>([])
const searching = ref(false)
const importing = ref<string | null>(null)
const error = ref('')
let timer: ReturnType<typeof setTimeout> | undefined
let controller: AbortController | undefined

function message(cause: unknown, fallback: string): string {
  return cause instanceof Error && cause.message ? cause.message : fallback
}

async function search(text: string): Promise<void> {
  controller?.abort()
  if (text.trim().length < 2) {
    results.value = []
    searching.value = false
    return
  }
  const current = new AbortController()
  controller = current
  searching.value = true
  error.value = ''
  try {
    const found = await searchRegistry(text.trim(), current.signal)
    if (!current.signal.aborted) results.value = found
  } catch (cause: unknown) {
    if (!current.signal.aborted) error.value = message(cause, 'The MCP Registry is unreachable.')
  } finally {
    if (controller === current) searching.value = false
  }
}

watch(query, (text) => {
  clearTimeout(timer)
  timer = setTimeout(() => void search(text), 300)
})
onUnmounted(() => {
  clearTimeout(timer)
  controller?.abort()
})

async function use(server: RegistryServer): Promise<void> {
  importing.value = server.name
  error.value = ''
  try {
    emit('imported', await importFromRegistry(server.name, server.version))
  } catch (cause: unknown) {
    error.value = message(cause, `${server.title} could not be imported.`)
  } finally {
    importing.value = null
  }
}
</script>

<template>
  <div
    class="space-y-2 rounded-lg border border-dashed border-border bg-muted/30 p-3"
    data-testid="plugin-registry-panel"
  >
    <div class="relative">
      <Search
        :size="14"
        class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted-foreground"
        aria-hidden="true"
      />
      <Input
        v-model="query"
        class="pl-8"
        placeholder="Search the MCP Registry"
        aria-label="Search the MCP Registry"
        data-testid="plugin-registry-search"
      />
    </div>
    <p class="text-xs text-muted-foreground">
      Anyone can publish to the registry. Check what an entry fills in before you save.
    </p>
    <div v-if="searching" class="flex justify-center py-3"><LoadingSpinner :size="16" /></div>
    <ul
      v-else-if="results.length"
      class="max-h-64 divide-y divide-border overflow-y-auto rounded-md border border-border bg-card"
    >
      <li
        v-for="server in results"
        :key="server.name"
        class="flex items-center gap-3 px-3 py-2"
        :data-testid="`plugin-registry-result-${server.name}`"
      >
        <span class="min-w-0 flex-1">
          <span class="flex items-center gap-2">
            <span class="truncate text-sm font-medium">{{ server.title }}</span>
            <Badge v-if="server.integration_id" variant="secondary" class="shrink-0"
              >Integration</Badge
            >
          </span>
          <span class="block truncate text-xs text-muted-foreground"
            >{{ server.name }} · {{ server.version }}</span
          >
          <span v-if="server.description" class="line-clamp-1 text-xs text-muted-foreground">{{
            server.description
          }}</span>
        </span>
        <Button
          size="sm"
          variant="outline"
          type="button"
          :disabled="importing !== null"
          :data-testid="`plugin-registry-use-${server.name}`"
          @click="use(server)"
          >{{ importing === server.name ? 'Adding…' : 'Use' }}</Button
        >
      </li>
    </ul>
    <p
      v-else-if="query.trim().length >= 2 && !error"
      class="py-2 text-center text-xs text-muted-foreground"
    >
      No servers found.
    </p>
    <p v-if="error" class="text-xs text-destructive" role="alert">{{ error }}</p>
    <div class="flex justify-end">
      <Button size="sm" variant="ghost" type="button" @click="emit('cancel')">Cancel</Button>
    </div>
  </div>
</template>
