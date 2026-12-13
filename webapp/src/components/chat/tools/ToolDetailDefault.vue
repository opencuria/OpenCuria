<script setup lang="ts">
import { computed, inject, ref } from 'vue'

import type { HarnessPart } from '@opencuria/chat-core/harness'
import { workspaceAttachmentTokens } from '@/lib/harnessAttachments'
import { isImageAttachment, toolAttachments } from '@opencuria/chat-core/harnessAttachments'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import {
  parseToolArguments,
  resolveToolName,
  truncatePreview,
} from '@opencuria/chat-core/toolDisplay'
import HarnessMentionImages from '../HarnessMentionImages.vue'

const props = defineProps<{
  part: HarnessPart
}>()
const workspaceId = inject(harnessWorkspaceIdKey, ref(''))

const toolName = computed(() => resolveToolName(props.part) || props.part.title || 'tool')
const args = computed(() => parseToolArguments(props.part))
const argsPreview = computed(() =>
  Object.keys(args.value).length ? truncatePreview(JSON.stringify(args.value, null, 2), 2000) : '',
)
const preview = computed(() => {
  const output = props.part.output || ''
  try {
    return truncatePreview(JSON.stringify(JSON.parse(output), null, 2))
  } catch {
    return truncatePreview(output)
  }
})
const workspaceImages = computed(() =>
  workspaceAttachmentTokens(
    toolAttachments(props.part).filter(isImageAttachment),
    (_attachment, index) => `Image attachment ${String(index + 1)}`,
  ),
)
</script>

<template>
  <div data-testid="tool-detail-default" class="min-w-0 space-y-1">
    <code class="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] text-muted-foreground">
      {{ toolName }}
    </code>
    <div v-if="argsPreview" class="mt-1 space-y-1">
      <p class="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Input</p>
      <pre
        data-testid="tool-detail-default-input"
        class="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px] text-muted-foreground"
        >{{ argsPreview }}</pre
      >
    </div>
    <div v-if="preview" class="space-y-1">
      <p class="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">Output</p>
      <pre
        data-testid="tool-detail-default-output"
        class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px]"
        :class="part.state === 'error' ? 'text-destructive' : 'text-muted-foreground'"
        >{{ preview }}</pre
      >
    </div>
    <p v-else-if="part.state === 'running'" class="mt-1 text-[11px] text-muted-foreground">
      Running…
    </p>
    <HarnessMentionImages
      v-if="workspaceImages.length"
      :tokens="workspaceImages"
      :workspace-id="workspaceId"
    />
  </div>
</template>
