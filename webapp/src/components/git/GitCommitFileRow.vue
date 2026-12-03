<script setup lang="ts">
/** A file changed by a commit: line counts, copy action; a click selects its diff. */
import { computed } from 'vue'
import type { GitCommitFile } from '@opencuria/chat-core/gitTypes'
import { useGitStore } from '@/stores/git'
import CopyButton from '@/components/common/CopyButton.vue'
import GitFileRow from './GitFileRow.vue'

const props = defineProps<{
  file: GitCommitFile
  /** Depth in the folder tree; list rows have none. */
  depth?: number
}>()

const store = useGitStore()

const STATUS_LABELS: Record<GitCommitFile['status'], string> = {
  M: 'Modified',
  A: 'Added',
  D: 'Deleted',
  R: 'Renamed',
  C: 'Copied',
  U: 'Unmerged',
}

const selected = computed(
  () =>
    store.expandedFilePath === props.file.newPath || store.expandedFilePath === props.file.oldPath,
)

const title = computed(() =>
  props.file.oldPath !== props.file.newPath
    ? `${props.file.oldPath} → ${props.file.newPath}`
    : props.file.newPath,
)

const indent = computed(() =>
  props.depth === undefined ? undefined : { paddingLeft: `${String(6 + props.depth * 14)}px` },
)

function select(): void {
  store.selectCommitFile(selected.value ? null : props.file.newPath)
}
</script>

<template>
  <GitFileRow
    :path="file.newPath"
    :status="file.status"
    :selected="selected"
    :status-title="STATUS_LABELS[file.status]"
    :style="indent"
    :data-testid="`git-cdv-file-${file.newPath}`"
    :title="title"
    @click="select"
  >
    <span v-if="file.additions > 0" class="shrink-0 text-[10px] text-success">
      +{{ file.additions }}
    </span>
    <span v-if="file.deletions > 0" class="shrink-0 text-[10px] text-error">
      −{{ file.deletions }}
    </span>
    <CopyButton
      :text="file.newPath"
      label="file path"
      size="icon-sm"
      class="h-5 w-5 shrink-0 opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100 [@media(hover:none)]:opacity-100"
      :data-testid="`git-cdv-copy-${file.newPath}`"
    />
  </GitFileRow>
</template>
