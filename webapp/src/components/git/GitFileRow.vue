<script setup lang="ts">
/**
 * One file of a git change list: file icon, name with its folder, the
 * caller's actions (default slot) and the status letter. A copyable row
 * shows the full path on its name and copies it on double click.
 */
import type { GitFileStatus } from '@opencuria/chat-core/gitTypes'
import { GIT_STATUS_LABELS } from '@opencuria/chat-core/gitModel'
import { copyToClipboard } from '@/stores/clipboard'
import WorkspaceFileIcon from '@/components/files/WorkspaceFileIcon.vue'

const props = defineProps<{
  path: string
  status: GitFileStatus
  selected: boolean
  copyable?: boolean
  /** Tooltip of the status letter (default: the git status name). */
  statusTitle?: string
}>()

const STATUS_COLORS: Record<GitFileStatus, string> = {
  M: 'text-warning',
  A: 'text-success',
  D: 'text-error',
  R: 'text-purple-500',
  C: 'text-purple-500',
  U: 'text-muted-foreground',
}

function fileName(path: string): string {
  return path.split('/').pop() ?? path
}

function dirName(path: string): string {
  const parts = path.split('/')
  return parts.length > 1 ? parts.slice(0, -1).join('/') : ''
}

function onNameDoubleClick(event: MouseEvent): void {
  if (!props.copyable) return
  event.stopPropagation()
  void copyToClipboard(props.path, 'file path')
}
</script>

<template>
  <div
    class="group flex cursor-pointer items-center gap-1.5 rounded-md px-1.5 py-1 hover:bg-muted"
    :class="{ 'bg-muted': selected }"
  >
    <WorkspaceFileIcon :path="path" :size="15" />
    <span
      class="min-w-0 flex-1 truncate text-xs text-foreground"
      :title="copyable ? path : undefined"
      @dblclick="onNameDoubleClick"
    >
      {{ fileName(path) }}
      <span class="text-muted-foreground">{{ dirName(path) }}</span>
    </span>
    <slot />
    <span
      class="w-3 shrink-0 text-center text-[10px] font-semibold"
      :class="STATUS_COLORS[status]"
      :title="statusTitle ?? GIT_STATUS_LABELS[status]"
    >
      {{ status }}
    </span>
  </div>
</template>
