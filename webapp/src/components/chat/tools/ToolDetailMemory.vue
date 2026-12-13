<script setup lang="ts">
import { computed } from 'vue'

import type { HarnessPart } from '@opencuria/chat-core/harness'
import { parseToolArguments, stringArg, truncatePreview } from '@opencuria/chat-core/toolDisplay'
import ToolMemoryEntries from './ToolMemoryEntries.vue'
import { memoryEntries, parseOutputRecord } from './toolOutput'

const props = defineProps<{
  part: HarnessPart
}>()

const args = computed(() => parseToolArguments(props.part))
const operation = computed(() => stringArg(args.value, 'operation'))
const requestedEntries = computed(() => memoryEntries(args.value['entries']))
const threadIds = computed(() =>
  Array.isArray(args.value['thread_ids'])
    ? args.value['thread_ids'].filter((item): item is string => typeof item === 'string')
    : [],
)
const outputData = computed(() => parseOutputRecord(props.part.output))
const citations = computed(() => {
  const data = outputData.value
  if (!data) return []
  return memoryEntries(data['citations'] ?? data['entries'] ?? data['sources'])
})
const preview = computed(() => {
  if (outputData.value) {
    if (
      citations.value.length &&
      Object.keys(outputData.value).every((key) =>
        ['citations', 'entries', 'sources'].includes(key),
      )
    )
      return ''
    return truncatePreview(JSON.stringify(outputData.value, null, 2))
  }
  return truncatePreview(props.part.output)
})
</script>

<template>
  <div data-testid="tool-detail-memory" class="min-w-0 space-y-2">
    <p v-if="operation" class="text-[11px] text-muted-foreground">{{ operation }}</p>
    <ToolMemoryEntries
      v-if="requestedEntries.length"
      title="Requested entries"
      :entries="requestedEntries"
    />
    <div v-if="threadIds.length" class="text-[11px] text-muted-foreground">
      Threads: <code class="font-mono">{{ threadIds.join(', ') }}</code>
    </div>
    <ToolMemoryEntries v-if="citations.length" title="Citations" :entries="citations" />
    <pre
      v-if="preview"
      data-testid="tool-detail-memory-output"
      class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px]"
      :class="part.state === 'error' ? 'text-destructive' : 'text-muted-foreground'"
      >{{ preview }}</pre
    >
    <p v-else-if="part.state === 'running'" class="text-[11px] text-muted-foreground">
      Reading memory…
    </p>
  </div>
</template>
