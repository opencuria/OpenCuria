<script setup lang="ts">
/**
 * Workspace status line of the chat header: a status dot and text that open
 * the resource panel; a nearly full disk adds a quiet hint.
 */
import { computed, ref } from 'vue'
import { HardDrive, Loader2 } from '@lucide/vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { describeDiskUsage } from '@opencuria/chat-core/workspaceDisk'
import { USAGE_LEVEL_CLASSES } from '@/lib/workspaceDisk'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import WorkspaceStatusPanel from '@/components/workspaces/WorkspaceStatusPanel.vue'

const props = defineProps<{
  workspace: Workspace
  transitionLabel: string | null
  autoStopLabel: string | null
  runnerOffline: boolean
  hasActiveSession: boolean
  canEdit: boolean
}>()

const emit = defineEmits<{
  'increase-disk': []
}>()

const open = ref(false)

const dotClass = computed(() => {
  if (props.runnerOffline) return 'bg-muted-foreground/40'
  if (props.workspace.intervention_required || props.transitionLabel) return 'bg-amber-500'
  if (['failed', 'delete_failed'].includes(props.workspace.status)) return 'bg-destructive'
  if (props.workspace.status !== 'running') return 'bg-muted-foreground/40'
  if (props.hasActiveSession) return 'bg-amber-500'
  return 'bg-green-500'
})

const text = computed(() => {
  if (props.runnerOffline) return 'Runner offline'
  if (props.workspace.intervention_required) return 'Checking state'
  if (props.transitionLabel) return props.transitionLabel
  if (props.autoStopLabel) return props.autoStopLabel
  return props.workspace.status
})

/** Only a nearly full disk is surfaced inline; everything else lives in the popover. */
const diskAlert = computed(() => {
  if (!props.workspace.disk_usage) return null
  const disk = describeDiskUsage(props.workspace.disk_usage)
  return disk.level === 'ok' ? null : disk
})

function handleIncreaseDisk(): void {
  if (!props.canEdit) return
  open.value = false
  emit('increase-disk')
}
</script>

<template>
  <Popover v-model:open="open">
    <PopoverTrigger as-child>
      <button
        type="button"
        class="flex shrink-0 items-center gap-1.5 rounded-sm transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/50 data-[state=open]:text-foreground"
        title="Workspace status"
        data-testid="workspace-chat-header-status-trigger"
      >
        <span class="size-1.5 shrink-0 rounded-full" :class="dotClass" aria-hidden="true" />
        <Loader2 v-if="transitionLabel" :size="11" class="shrink-0 animate-spin" />
        <span class="truncate">{{ text }}</span>
        <template v-if="diskAlert">
          <span aria-hidden="true">·</span>
          <span
            class="flex items-center gap-1"
            :class="USAGE_LEVEL_CLASSES[diskAlert.level].text"
            data-testid="workspace-chat-header-disk-alert"
          >
            <HardDrive :size="11" aria-hidden="true" />
            Disk {{ diskAlert.percent }}% full
          </span>
        </template>
      </button>
    </PopoverTrigger>
    <PopoverContent align="start" class="w-80" @open-auto-focus.prevent>
      <WorkspaceStatusPanel
        :workspace="workspace"
        :runner-offline="runnerOffline"
        :can-edit="canEdit"
        @increase-disk="handleIncreaseDisk"
      />
    </PopoverContent>
  </Popover>
</template>
