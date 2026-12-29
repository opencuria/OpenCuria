<script setup lang="ts">
import { computed, inject, ref } from 'vue'
import { AppWindow, Play, RefreshCw, RotateCcw, Square, Trash2, X } from '@lucide/vue'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import CopyButton from '@/components/common/CopyButton.vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { usePreviewsStore } from '@/stores/previews'
import { useProcessesStore } from '@/stores/processes'
import { useSidePanelStore } from '@/stores/sidePanel'
import type { WorkspaceProcess } from '@opencuria/client/types/workspaces'

const emit = defineEmits<{
  close: []
}>()

const workspaceIdRef = inject(harnessWorkspaceIdKey, ref(''))
const processesStore = useProcessesStore()
const previews = usePreviewsStore()
const sidePanel = useSidePanelStore()

const workspaceId = computed(() => workspaceIdRef.value)
const processes = computed((): WorkspaceProcess[] => processesStore.processesFor(workspaceId.value))
const loading = computed(() => processesStore.isLoading(workspaceId.value))
const error = computed(() => processesStore.errorFor(workspaceId.value))

function statusVariant(
  status: WorkspaceProcess['status'],
): 'secondary' | 'outline' | 'destructive' | 'default' {
  switch (status) {
    case 'running':
      return 'secondary'
    case 'exited':
      return 'outline'
    case 'killed':
    case 'failed':
      return 'destructive'
    default:
      return 'outline'
  }
}

function isRunning(process: WorkspaceProcess): boolean {
  return process.status === 'running'
}

function displayStatus(process: WorkspaceProcess): string {
  return process.run_count === 0 && !isRunning(process) ? 'Not started' : process.status
}

function hasStarted(process: WorkspaceProcess): boolean {
  return process.run_count !== 0
}

function isTemp(process: WorkspaceProcess): boolean {
  return process.kind === 'temp'
}

function displayName(process: WorkspaceProcess): string {
  return process.name || process.id.slice(0, 8)
}

function stopping(processId: string): boolean {
  return processesStore.isStopping(processId)
}

function restarting(processId: string): boolean {
  return processesStore.isRestarting(processId)
}

function deleting(processId: string): boolean {
  return processesStore.isDeleting(processId)
}

async function handleRefresh(): Promise<void> {
  await processesStore.fetchProcesses(workspaceId.value, { live: true })
}

async function handleStop(process: WorkspaceProcess): Promise<void> {
  await processesStore.stopProcess(workspaceId.value, process.id)
}

async function handleRestart(process: WorkspaceProcess): Promise<void> {
  await processesStore.restartProcess(workspaceId.value, process.id)
}

async function handleStart(process: WorkspaceProcess): Promise<void> {
  // Restart the stored config of a stopped process.
  await processesStore.restartProcess(workspaceId.value, process.id)
}

/** Show the process's web app in the side panel's Preview tab. */
function handlePreview(process: WorkspaceProcess): void {
  previews.select(workspaceId.value, process.name)
  sidePanel.open('preview')
  emit('close')
}

/** Process waiting for the delete confirmation. */
const pendingDelete = ref<WorkspaceProcess | null>(null)

function handleDelete(process: WorkspaceProcess): void {
  pendingDelete.value = process
}

function closeDeleteDialog(open: boolean): void {
  if (!open) pendingDelete.value = null
}

async function confirmDelete(): Promise<void> {
  const process = pendingDelete.value
  pendingDelete.value = null
  if (process) await processesStore.deleteProcess(workspaceId.value, process.id)
}
</script>

<template>
  <div class="px-4 py-3" data-testid="composer-process-sheet">
    <div class="flex items-center justify-between gap-2">
      <h3 class="text-sm font-medium text-foreground">Background processes</h3>
      <div class="flex items-center gap-1">
        <Button
          type="button"
          variant="ghost"
          size="xs"
          :disabled="loading"
          title="Refresh processes"
          data-testid="composer-process-refresh"
          @click="handleRefresh"
        >
          <RefreshCw :size="14" :class="loading ? 'animate-spin' : ''" />
          Refresh
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          class="h-7 w-7 shrink-0 text-muted-foreground"
          title="Close processes"
          data-testid="composer-process-close"
          @click="emit('close')"
        >
          <X :size="14" />
        </Button>
      </div>
    </div>

    <p
      v-if="error && processes.length === 0"
      class="mt-3 text-sm text-destructive"
      data-testid="composer-process-error"
    >
      {{ error }}
    </p>
    <p
      v-else-if="processes.length === 0"
      class="mt-3 text-sm text-muted-foreground"
      data-testid="composer-process-empty"
    >
      No background processes yet.
    </p>
    <ul
      v-else
      class="mt-3 flex max-h-64 flex-col gap-2 overflow-y-auto"
      data-testid="composer-process-list"
    >
      <li
        v-for="process in processes"
        :key="process.id"
        class="flex flex-col gap-1 rounded-md border border-border px-3 py-2"
        data-testid="composer-process-row"
      >
        <div class="flex items-center gap-2">
          <span
            class="min-w-0 flex-1 truncate text-sm font-medium text-foreground"
            :title="process.name || process.id"
          >
            {{ displayName(process) }}
          </span>
          <Badge :variant="statusVariant(process.status)">{{ displayStatus(process) }}</Badge>
          <Badge
            v-if="isTemp(process)"
            variant="outline"
            title="Temporary session process — stopped automatically when the agent run finishes"
            data-testid="composer-process-temp"
          >
            temp
          </Badge>
          <span
            v-if="(process.run_count ?? 0) > 1"
            class="shrink-0 text-xs text-muted-foreground"
            data-testid="composer-process-run"
          >
            run {{ process.run_count }}
          </span>
          <Button
            v-if="process.preview_url && !isTemp(process)"
            type="button"
            variant="ghost"
            size="xs"
            title="Show the web app next to the chat"
            data-testid="composer-process-preview"
            @click="handlePreview(process)"
          >
            <AppWindow :size="13" />
            Preview
          </Button>
          <Button
            v-if="!isRunning(process) && !isTemp(process)"
            type="button"
            variant="ghost"
            size="xs"
            :disabled="restarting(process.id)"
            title="Start process"
            data-testid="composer-process-start"
            @click="handleStart(process)"
          >
            <Play :size="13" />
            Start
          </Button>
          <Button
            v-if="!isTemp(process) && (hasStarted(process) || isRunning(process))"
            type="button"
            variant="ghost"
            size="xs"
            :disabled="restarting(process.id)"
            title="Restart process"
            data-testid="composer-process-restart"
            @click="handleRestart(process)"
          >
            <RotateCcw :size="13" />
            Restart
          </Button>
          <Button
            v-if="isRunning(process)"
            type="button"
            variant="ghost"
            size="xs"
            :disabled="stopping(process.id)"
            title="Stop process"
            data-testid="composer-process-stop"
            @click="handleStop(process)"
          >
            <Square :size="13" />
            Stop
          </Button>
          <Button
            v-if="!isTemp(process)"
            type="button"
            variant="ghost"
            size="xs"
            :disabled="deleting(process.id)"
            title="Delete process"
            data-testid="composer-process-delete"
            @click="handleDelete(process)"
          >
            <Trash2 :size="13" />
            Delete
          </Button>
        </div>
        <p
          class="truncate font-mono text-xs text-muted-foreground"
          :title="process.command"
          data-testid="composer-process-command"
        >
          {{ process.command }}
        </p>
        <div class="flex min-w-0 items-center gap-1">
          <span
            v-if="process.log_path"
            class="min-w-0 truncate font-mono text-xs text-muted-foreground"
            :title="process.log_path"
            data-testid="composer-process-log-path"
          >
            {{ process.log_path }}
          </span>
          <span v-else class="text-xs text-muted-foreground">—</span>
          <CopyButton
            v-if="process.log_path"
            :text="process.log_path"
            label="log path"
            size="icon-xs"
            data-testid="composer-process-copy"
            class="size-5 rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground [&_svg]:size-3"
          />
        </div>
      </li>
    </ul>

    <ConfirmDialog
      :open="pendingDelete !== null"
      title="Delete process?"
      :description="`Delete process '${pendingDelete?.name || pendingDelete?.id}' from the list?`"
      confirm-label="Delete"
      test-id="composer-process-delete"
      @update:open="closeDeleteDialog"
      @confirm="confirmDelete"
    />
  </div>
</template>
