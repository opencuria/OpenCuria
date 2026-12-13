<script setup lang="ts">
import { computed } from 'vue'

import type { HarnessPart } from '@opencuria/chat-core/harness'
import { parseToolArguments, stringArg, truncatePreview } from '@opencuria/chat-core/toolDisplay'

const props = defineProps<{
  part: HarnessPart
}>()

const url = computed(() => {
  const fromMeta = props.part.meta?.['url']
  if (typeof fromMeta === 'string' && fromMeta) return fromMeta
  return stringArg(parseToolArguments(props.part), 'url')
})

/** The agent picks the URL: only web URLs become links, never `javascript:`. */
const href = computed(() => {
  try {
    const { protocol } = new URL(url.value)
    return protocol === 'https:' || protocol === 'http:' ? url.value : ''
  } catch {
    return ''
  }
})

const format = computed(() => {
  const fromMeta = props.part.meta?.['format']
  if (typeof fromMeta === 'string' && fromMeta) return fromMeta
  return stringArg(parseToolArguments(props.part), 'format')
})

const preview = computed(() => truncatePreview(props.part.output || ''))
</script>

<template>
  <div data-testid="tool-detail-webfetch" class="min-w-0 space-y-1">
    <a
      v-if="href"
      :href="href"
      target="_blank"
      rel="noopener noreferrer"
      class="block truncate font-mono text-[11px] text-primary hover:underline"
      >{{ url }}</a
    >
    <p v-else-if="url" class="truncate font-mono text-[11px] text-muted-foreground">{{ url }}</p>
    <p v-if="format" class="text-[11px] text-muted-foreground">{{ format }}</p>
    <pre
      v-if="preview"
      class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px] text-muted-foreground"
      >{{ preview }}</pre
    >
    <p v-else-if="part.state === 'running'" class="text-[11px] text-muted-foreground">Fetching…</p>
  </div>
</template>
