<script setup lang="ts">
import { computed, inject, ref } from 'vue'

import WorkspaceFileIcon from '@/components/files/WorkspaceFileIcon.vue'

import type { HarnessPart } from '@opencuria/chat-core/harness'
import { parseToolArguments, stringArg, truncatePreview } from '@opencuria/chat-core/toolDisplay'
import { workspaceAttachmentTokens } from '@/lib/harnessAttachments'
import {
  isImageAttachment,
  isPdfAttachment,
  toolAttachments,
  type ToolAttachment,
} from '@opencuria/chat-core/harnessAttachments'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import HarnessMentionImages from '../HarnessMentionImages.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'

const props = defineProps<{
  part: HarnessPart
}>()
const workspaceId = inject(harnessWorkspaceIdKey, ref(''))

function safeBasename(value: unknown): string {
  if (typeof value !== 'string' || !value) return ''
  const trimmed = value.replace(/\/+$/, '')
  if (!trimmed) return ''
  const slash = trimmed.lastIndexOf('/')
  return slash >= 0 ? trimmed.slice(slash + 1) : trimmed
}

function attachmentFileName(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) return ''
  const trimmed = value.trim()
  return safeBasename(trimmed) || trimmed
}

const metaPath = computed(() => {
  try {
    const fromMeta = props.part?.meta?.['path']
    if (typeof fromMeta === 'string' && fromMeta) return fromMeta
    return ''
  } catch {
    return ''
  }
})

const argsPath = computed(() => {
  try {
    if (!props.part) return ''
    return stringArg(parseToolArguments(props.part), 'path')
  } catch {
    return ''
  }
})

const path = computed(() => metaPath.value || argsPath.value)

const preview = computed(() => {
  try {
    const output = props.part?.output
    return truncatePreview(typeof output === 'string' ? output : String(output ?? ''))
  } catch {
    return ''
  }
})

const attachments = computed(() => toolAttachments(props.part))
const workspaceImages = computed(() =>
  workspaceAttachmentTokens(
    attachments.value.filter(isImageAttachment),
    (attachment) => attachmentFileName(attachment.filename) || safeBasename(path.value),
  ),
)
const pdfs = computed(() => attachments.value.filter(isPdfAttachment))

/**
 * Filename priority: attachment.filename > basename(meta.path) >
 * basename(tool args path) > "document.pdf".
 */
function pdfFileNameFor(attachment: ToolAttachment): string {
  return (
    attachmentFileName(attachment.filename) ||
    safeBasename(metaPath.value) ||
    safeBasename(argsPath.value) ||
    'document.pdf'
  )
}

function openPdf(attachment: ToolAttachment): void {
  if (!workspaceId.value) return
  void useFileExplorerStore().openPath(workspaceId.value, attachment.path, {
    revealInExplorer: false,
  })
}
</script>

<template>
  <div data-testid="tool-detail-read" class="min-w-0 space-y-1">
    <div v-if="path" class="flex items-center gap-1.5">
      <WorkspaceFileIcon :path="path" :size="14" />
      <code class="block min-w-0 flex-1 truncate font-mono text-[11px] text-muted-foreground">{{
        path
      }}</code>
    </div>
    <HarnessMentionImages
      v-if="workspaceImages.length"
      :tokens="workspaceImages"
      :workspace-id="workspaceId"
    />
    <div v-if="pdfs.length" class="space-y-1">
      <button
        v-for="(attachment, index) in pdfs"
        :key="`${attachment.path}-${index}`"
        type="button"
        data-testid="tool-detail-read-pdf"
        class="flex items-center gap-1.5 font-mono text-[11px] text-primary hover:underline"
        @click="openPdf(attachment)"
      >
        <WorkspaceFileIcon :path="pdfFileNameFor(attachment)" :size="14" class="shrink-0" />
        <span class="truncate">PDF attachment · {{ pdfFileNameFor(attachment) }}</span>
      </button>
    </div>
    <pre
      v-if="preview"
      class="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border/60 bg-muted/40 px-2.5 py-2 font-mono text-[11px] text-muted-foreground"
      >{{ preview }}</pre
    >
    <p v-else-if="part?.state === 'running'" class="text-[11px] text-muted-foreground">Reading…</p>
  </div>
</template>
