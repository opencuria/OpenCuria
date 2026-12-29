<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { Button } from '@/components/ui/button'
import {
  Square,
  Play,
  Trash2,
  Camera,
  Loader2,
  RotateCcw,
  MoreHorizontal,
  Pencil,
  AlertTriangle,
} from '@lucide/vue'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useAuthStore } from '@/stores/auth'
import { useRunnerStore } from '@/stores/runners'
import { canManageRunner } from '@opencuria/chat-core/runnerAccess'
import { getWorkspaceActionAvailability } from '@opencuria/chat-core/workspaceLifecycle'
import { isOwnWorkspace, workspaceAllows } from '@opencuria/chat-core/workspaceAccess'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import EditWorkspaceDialog from './EditWorkspaceDialog.vue'

const props = defineProps<{
  workspace: Workspace
  size?: 'default' | 'sm'
  hideDestructive?: boolean
}>()

const emit = defineEmits<{
  captureImage: []
  recreate: []
}>()

const editDialog = ref<{ show: () => Promise<void> } | null>(null)

function inspectRunner() {
  window.dispatchEvent(
    new CustomEvent('opencuria:open-settings', {
      detail: { tab: 'runners', runnerId: props.workspace.runner_id, runnerActivity: true },
    }),
  )
}

const workspaceStore = useWorkspaceStore()
const auth = useAuthStore()
const runnerStore = useRunnerStore()
/** Recovery status is part of the runner's storage detail (admin settings) for its managers. */
const inspectsRunner = computed(() => {
  const runner = runnerStore.runnerById(props.workspace.runner_id)
  return auth.isAdmin && (!runner || canManageRunner(runner, auth))
})
const isTransitioning = computed(() => workspaceStore.isWorkspaceTransitioning(props.workspace.id))
const transitionLabel = computed(() =>
  workspaceStore.getWorkspaceTransitionLabel(props.workspace.id),
)
const isRunnerOfflineState = computed(
  () => !props.workspace.runner_online && props.workspace.status !== 'deleted',
)
const actions = computed(() =>
  getWorkspaceActionAvailability(props.workspace, isTransitioning.value),
)
/** Members it is shared with for less than management get no controls at all. */
const manages = computed(() => workspaceAllows(props.workspace, 'manage'))
/** Captured images belong to the owner. */
const owns = computed(() => isOwnWorkspace(props.workspace))

const canStop = computed(() => !isRunnerOfflineState.value && props.workspace.status === 'running')
const canResume = computed(() => isRunnerOfflineState.value || props.workspace.status === 'stopped')
const canRemove = computed(() =>
  ['running', 'stopped', 'failed', 'delete_failed'].includes(props.workspace.status),
)
const canCaptureImage = computed(
  () =>
    !isRunnerOfflineState.value &&
    (props.workspace.status === 'running' || props.workspace.status === 'stopped'),
)
const canRecreate = computed(
  () =>
    !isRunnerOfflineState.value &&
    Boolean(props.workspace.base_image ?? props.workspace.pending_base_image) &&
    ['running', 'stopped', 'failed'].includes(props.workspace.status),
)
const captureBlockedByCredentials = computed(
  () =>
    canCaptureImage.value &&
    props.workspace.status === 'stopped' &&
    props.workspace.credentials_present,
)
const captureTitle = computed(() =>
  captureBlockedByCredentials.value
    ? 'Credentials are still on disk. Stop the workspace to remove them before capturing. If it was stopped externally, resume and stop it again.'
    : 'Capture image',
)

function handleEdit(e: Event): void {
  e.stopPropagation()
  void editDialog.value?.show()
}

function handleStop(e: Event): void {
  e.stopPropagation()
  void workspaceStore.stopWorkspace(props.workspace.id)
}

function handleResume(e: Event): void {
  e.stopPropagation()
  void workspaceStore.resumeWorkspace(props.workspace.id)
}

/** The remove confirmation is open. */
const confirmingRemove = ref(false)

function handleRemove(e: Event): void {
  e.stopPropagation()
  confirmingRemove.value = true
}

function confirmRemove(): void {
  void workspaceStore.removeWorkspace(props.workspace.id)
}

function handleCaptureImage(e: Event): void {
  e.stopPropagation()
  emit('captureImage')
}

function handleRecreate(e: Event): void {
  e.stopPropagation()
  emit('recreate')
}
</script>

<template>
  <div
    v-if="workspace.status !== 'deleted' && manages"
    class="flex shrink-0 items-center gap-1"
    @click.stop
  >
    <Button
      v-if="isTransitioning && !workspace.intervention_required"
      variant="ghost"
      :size="size || 'default'"
      :title="transitionLabel || 'Workspace action in progress'"
      disabled
    >
      <Loader2 :size="14" class="animate-spin" />
      <span class="max-w-24 truncate">{{ transitionLabel || 'Working' }}</span>
    </Button>
    <Button
      v-else-if="canStop && !hideDestructive"
      variant="ghost"
      :size="size || 'default'"
      title="Stop workspace"
      :disabled="!actions.stop"
      @click="handleStop"
    >
      <Square :size="14" />
      Stop
    </Button>
    <Button
      v-else-if="canResume"
      variant="secondary"
      :size="size || 'default'"
      :title="isRunnerOfflineState ? 'Runner offline' : 'Resume workspace'"
      :disabled="!actions.start"
      @click="handleResume"
    >
      <Play :size="14" />
      Start
    </Button>
    <DropdownMenu>
      <DropdownMenuTrigger as-child>
        <Button
          variant="ghost"
          :size="size === 'sm' ? 'icon-sm' : 'icon'"
          title="More workspace actions"
          :aria-label="`More actions for ${workspace.name}`"
          class="text-muted-foreground"
        >
          <MoreHorizontal :size="16" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" class="w-56" @click.stop>
        <template v-if="workspace.intervention_required">
          <DropdownMenuLabel
            role="alert"
            class="whitespace-normal text-xs font-normal text-destructive"
          >
            {{
              isRunnerOfflineState
                ? 'Runner offline. Recovery continues when it reconnects.'
                : 'Checking the interrupted operation automatically. Actions unlock after recovery.'
            }}
          </DropdownMenuLabel>
          <DropdownMenuItem v-if="inspectsRunner" @select="inspectRunner">
            <AlertTriangle />
            View recovery status
          </DropdownMenuItem>
          <DropdownMenuSeparator />
        </template>
        <DropdownMenuItem :disabled="!actions.edit" @select="handleEdit">
          <Pencil />
          Edit workspace
        </DropdownMenuItem>
        <DropdownMenuItem
          v-if="canCaptureImage && owns"
          :title="captureTitle"
          :disabled="!actions.capture"
          @select="handleCaptureImage"
        >
          <Camera />
          Capture image
        </DropdownMenuItem>
        <DropdownMenuItem
          v-if="canRecreate && !hideDestructive"
          data-testid="workspace-actions-recreate"
          :disabled="!actions.reset"
          @select="handleRecreate"
        >
          <RotateCcw />
          Reset workspace
        </DropdownMenuItem>
        <template v-if="canRemove && !hideDestructive">
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="destructive"
            :disabled="!actions.remove"
            @select="handleRemove"
          >
            <Trash2 />
            {{ workspace.status === 'delete_failed' ? 'Retry removal' : 'Remove workspace' }}
          </DropdownMenuItem>
        </template>
      </DropdownMenuContent>
    </DropdownMenu>
    <EditWorkspaceDialog
      ref="editDialog"
      :workspace="workspace"
      :disabled="!actions.edit"
      hide-trigger
    />
    <ConfirmDialog
      v-model:open="confirmingRemove"
      title="Remove workspace?"
      description="Are you sure you want to remove this workspace? This action cannot be undone."
      confirm-label="Remove"
      test-id="remove-workspace"
      @confirm="confirmRemove"
    />
  </div>
</template>
