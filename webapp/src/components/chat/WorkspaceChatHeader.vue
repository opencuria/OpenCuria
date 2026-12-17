<script setup lang="ts">
/**
 * WorkspaceChatHeader — minimal chat header (inspired by the OpenWebUI navbar).
 *
 * No bar: transparent, no border. On the left the chat name is shown large,
 * below it the workspace name (inline editable via click/pencil) plus status.
 * The status opens a resource popover; a nearly full disk adds a quiet hint
 * next to it.
 * Inside a subagent session the title becomes a breadcrumb (root › … › parent
 * › current) with a back-arrow to the direct parent. On the right: new chat,
 * background processes, `…` menu with start/stop, edit, capture, reset and
 * delete, then
 * the side-panel toggle. The header only spans the chat area — with the side
 * panel open these buttons always sit to the left of the panel, whose own
 * tab bar (Git/Desktop/Terminal/Files) takes the full panel width. The chat
 * list lives exclusively in the global sidebar; chat rename/delete happens
 * there.
 */
import { computed, ref, watch } from 'vue'
import type { Workspace } from '@opencuria/client/types/workspaces'
import {
  getWorkspaceActionAvailability,
  isWorkspaceLifecycleBusy,
} from '@opencuria/chat-core/workspaceLifecycle'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { formatSubagentType } from '@opencuria/chat-core/harnessSubtaskActivity'
import { versionLabel } from '@opencuria/chat-core/imageVersions'
import { isOwnWorkspace, workspaceAllows } from '@opencuria/chat-core/workspaceAccess'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { SidebarTrigger } from '@/components/ui/sidebar'
import SidePanelToggle from '@/components/chat/SidePanelToggle.vue'
import WorkspaceChatBreadcrumb from '@/components/chat/WorkspaceChatBreadcrumb.vue'
import WorkspaceChatStatus from '@/components/chat/WorkspaceChatStatus.vue'
import WorkspaceSharedMark from '@/components/workspaces/WorkspaceSharedMark.vue'
import {
  ArrowLeft,
  Camera,
  Check,
  Container,
  Ellipsis,
  Loader2,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Square,
  Trash2,
  X,
} from '@lucide/vue'

const props = defineProps<{
  workspace: Workspace
  activeChatTitle: string | null
  transitionLabel: string | null
  autoStopLabel: string | null
  runnerOffline: boolean
  sidePanelOpen: boolean
  processesActive: boolean
  runningProcessCount: number
  canPrompt: boolean
  hasActiveSession?: boolean
  /** Play a subtle entrance animation (home → chat transition). */
  animateEntrance?: boolean
  /** Root → current session chain. Length > 1 means a subagent is open. */
  chatLineage?: HarnessSession[]
}>()

const emit = defineEmits<{
  'new-chat': []
  'start-workspace': []
  'stop-workspace': []
  'save-workspace-name': [name: string]
  'edit-workspace': []
  'toggle-side-panel': []
  'toggle-processes': []
  'capture-image': []
  'recreate-workspace': []
  'increase-disk': []
  'delete-workspace': []
  'open-session': [sessionId: string]
}>()

const lineage = computed(() => props.chatLineage ?? [])
const currentSession = computed(() => lineage.value[lineage.value.length - 1] ?? null)
const parentSession = computed(() =>
  lineage.value.length >= 2 ? (lineage.value[lineage.value.length - 2] ?? null) : null,
)
const parentSessionId = computed(
  () => parentSession.value?.id ?? currentSession.value?.parent_id ?? null,
)
const showBreadcrumb = computed(() => lineage.value.length > 1)
const backToParentTitle = computed(() => {
  const title = parentSession.value?.title.trim()
  if (title) return `Back to ${title}`
  return 'Back to parent chat'
})
const currentAgentLabel = computed(() => {
  if (!currentSession.value?.parent_id) return null
  return formatSubagentType(currentSession.value.agent_name)
})

function openSession(sessionId: string): void {
  emit('open-session', sessionId)
}

function handleBackToParent(): void {
  if (!parentSessionId.value) return
  openSession(parentSessionId.value)
}

const editingWorkspace = ref(false)
const workspaceNameInput = ref('')

const baseVersionLabel = computed(() => versionLabel(props.workspace.base_image))
// Start/stop (same logic as WorkspaceActions): stop only for a running
// workspace with an online runner, start for a stopped workspace.
const isTransitioning = computed(
  () => props.transitionLabel !== null || isWorkspaceLifecycleBusy(props.workspace),
)
const actions = computed(() =>
  getWorkspaceActionAvailability(
    { ...props.workspace, runner_online: !props.runnerOffline },
    isTransitioning.value,
  ),
)
/** Lifecycle controls are for the owner and members it is shared with to manage. */
const manages = computed(() => workspaceAllows(props.workspace, 'manage'))
/** Captured images belong to the owner. */
const owns = computed(() => isOwnWorkspace(props.workspace))
const showStopButton = computed(() => !props.runnerOffline && props.workspace.status === 'running')
const showStartButton = computed(
  () => !showStopButton.value && (props.runnerOffline || props.workspace.status === 'stopped'),
)
const powerDisabled = computed(() => !actions.value.stop && !actions.value.start)
const powerTitle = computed(() => {
  if (isTransitioning.value) return props.transitionLabel ?? 'Workspace action in progress'
  if (showStopButton.value) return 'Stop workspace'
  if (props.runnerOffline) return 'Runner offline'
  return 'Start workspace'
})

function startWorkspaceRename(): void {
  if (!actions.value.edit) return
  workspaceNameInput.value = props.workspace.name
  editingWorkspace.value = true
}

function cancelWorkspaceRename(): void {
  editingWorkspace.value = false
  workspaceNameInput.value = ''
}

function saveWorkspaceRename(): void {
  if (!actions.value.edit) {
    cancelWorkspaceRename()
    return
  }
  const trimmed = workspaceNameInput.value.trim()
  editingWorkspace.value = false
  workspaceNameInput.value = ''
  if (!trimmed || trimmed === props.workspace.name) return
  emit('save-workspace-name', trimmed)
}

function handlePowerClick(): void {
  if (powerDisabled.value) return
  if (showStopButton.value) {
    emit('stop-workspace')
    return
  }
  emit('start-workspace')
}

watch(
  () => props.workspace.id,
  () => {
    editingWorkspace.value = false
    workspaceNameInput.value = ''
  },
)
</script>

<template>
  <header
    class="flex shrink-0 items-center gap-1 bg-transparent px-1.5 pb-1 pt-2 sm:px-2.5"
    data-testid="workspace-chat-header"
  >
    <SidebarTrigger class="shrink-0 text-muted-foreground" />

    <Button
      v-if="parentSessionId"
      variant="ghost"
      size="icon-sm"
      class="shrink-0"
      :title="backToParentTitle"
      :aria-label="backToParentTitle"
      data-testid="workspace-chat-header-back-to-parent"
      @click="handleBackToParent"
    >
      <ArrowLeft :size="16" />
    </Button>

    <!-- Left: chat name (large) or subagent breadcrumb + workspace name/status -->
    <div
      class="flex min-w-0 flex-1 flex-col justify-center"
      :class="animateEntrance ? 'chat-header-enter' : ''"
    >
      <div
        class="flex min-w-0 items-center gap-1.5 py-0.5"
        :data-testid="showBreadcrumb ? 'workspace-chat-header-breadcrumb' : undefined"
      >
        <WorkspaceChatBreadcrumb
          v-if="showBreadcrumb"
          :lineage="lineage"
          @open-session="openSession"
        />
        <div
          class="min-w-0 truncate text-left text-[15px] font-normal text-foreground"
          data-testid="workspace-chat-header-chat-title"
        >
          {{ activeChatTitle || 'New chat' }}
        </div>
        <span
          v-if="currentAgentLabel"
          class="shrink-0 text-xs font-normal text-muted-foreground"
          data-testid="workspace-chat-header-agent-type"
        >
          {{ currentAgentLabel }}
        </span>
      </div>
      <div
        class="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground"
        data-testid="workspace-chat-header-status"
      >
        <template v-if="editingWorkspace">
          <Input
            v-model="workspaceNameInput"
            class="h-6 min-w-0 flex-1 text-xs"
            maxlength="255"
            placeholder="Workspace name"
            data-testid="workspace-chat-header-name-input"
            :disabled="!actions.edit"
            @keydown.enter.prevent="saveWorkspaceRename"
            @keydown.esc.prevent="cancelWorkspaceRename"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-6 w-6 shrink-0"
            title="Save workspace name"
            data-testid="workspace-chat-header-name-save"
            :disabled="!actions.edit"
            @click="saveWorkspaceRename"
          >
            <Check :size="14" />
          </Button>
          <Button
            variant="ghost"
            size="icon-sm"
            class="h-6 w-6 shrink-0"
            title="Cancel"
            data-testid="workspace-chat-header-name-cancel"
            @click="cancelWorkspaceRename"
          >
            <X :size="14" />
          </Button>
        </template>
        <template v-else>
          <WorkspaceChatStatus
            :workspace="workspace"
            :transition-label="transitionLabel"
            :auto-stop-label="autoStopLabel"
            :runner-offline="runnerOffline"
            :has-active-session="hasActiveSession"
            :can-edit="actions.edit"
            @increase-disk="emit('increase-disk')"
          />
          <span class="shrink-0">·</span>
          <button
            type="button"
            class="min-w-0 truncate text-left transition-colors hover:text-foreground"
            :class="transitionLabel ? 'cursor-default' : 'cursor-pointer'"
            title="Rename workspace"
            data-testid="workspace-chat-header-name"
            :disabled="!actions.edit"
            @click="startWorkspaceRename"
          >
            {{ workspace.name }}
          </button>
          <WorkspaceSharedMark :workspace="workspace" />
          <span
            v-if="baseVersionLabel"
            class="hidden shrink-0 truncate sm:inline"
            :title="`Based on ${baseVersionLabel}`"
            data-testid="workspace-chat-header-version"
          >
            · {{ baseVersionLabel }}
          </span>
          <button
            v-if="actions.edit"
            type="button"
            class="hidden shrink-0 rounded p-0.5 text-muted-foreground opacity-0 transition-all hover:bg-muted hover:text-foreground focus-visible:opacity-100 sm:block [div:hover>&]:opacity-100"
            title="Rename workspace"
            data-testid="workspace-chat-header-rename"
            @click="startWorkspaceRename"
          >
            <Pencil :size="12" />
          </button>
        </template>
      </div>
    </div>

    <!-- Right: compact toggles + processes + overflow menu -->
    <div
      class="flex shrink-0 items-center gap-0.5"
      :class="animateEntrance ? 'chat-header-enter-stagger' : ''"
      data-testid="workspace-chat-header-actions"
    >
      <Button
        variant="ghost"
        size="icon-sm"
        title="New chat"
        data-testid="workspace-chat-header-new-chat"
        :disabled="isTransitioning"
        @click="emit('new-chat')"
      >
        <Plus :size="16" />
      </Button>
      <Button
        variant="ghost"
        size="icon-sm"
        title="Background processes"
        data-testid="workspace-chat-header-toggle-processes"
        :disabled="isTransitioning"
        @click="emit('toggle-processes')"
      >
        <span class="relative inline-flex">
          <Container :size="16" :class="processesActive ? 'text-primary' : ''" />
          <span
            v-if="runningProcessCount > 0"
            class="absolute -bottom-1 -right-1 flex h-3 min-w-3 items-center justify-center rounded-full bg-secondary px-0.5 text-[9px] leading-none text-secondary-foreground"
          >
            {{ runningProcessCount }}
          </span>
          <span
            v-else-if="processesActive"
            class="absolute -bottom-1 -right-1 h-2 w-2 rounded-full bg-primary"
            title="Background processes open"
          />
        </span>
      </Button>

      <DropdownMenu v-if="manages">
        <DropdownMenuTrigger as-child>
          <Button
            variant="ghost"
            size="icon-sm"
            title="Workspace actions"
            data-testid="workspace-chat-header-more"
            :disabled="isTransitioning"
          >
            <Ellipsis :size="16" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" class="w-56">
          <DropdownMenuItem
            v-if="showStopButton || showStartButton"
            class="text-xs"
            :disabled="powerDisabled"
            :title="powerTitle"
            :data-testid="
              showStopButton ? 'workspace-chat-header-stop' : 'workspace-chat-header-start'
            "
            @select="handlePowerClick"
          >
            <Loader2 v-if="isTransitioning" :size="14" class="animate-spin" />
            <Square v-else-if="showStopButton" :size="14" />
            <Play v-else :size="14" />
            {{ showStopButton ? 'Stop workspace' : 'Start workspace' }}
          </DropdownMenuItem>
          <DropdownMenuSeparator v-if="showStopButton || showStartButton" />
          <DropdownMenuItem
            class="text-xs"
            data-testid="workspace-chat-header-edit-workspace"
            :disabled="!actions.edit"
            @select="emit('edit-workspace')"
          >
            <Pencil :size="14" />
            Edit workspace
          </DropdownMenuItem>
          <DropdownMenuItem
            v-if="owns"
            class="text-xs"
            data-testid="workspace-chat-header-capture-image"
            :disabled="!actions.capture"
            @select="emit('capture-image')"
          >
            <Camera :size="14" />
            Capture image
          </DropdownMenuItem>
          <DropdownMenuItem
            v-if="workspace.base_image || workspace.pending_base_image"
            class="text-xs"
            data-testid="workspace-chat-header-recreate"
            :disabled="!actions.reset"
            @select="emit('recreate-workspace')"
          >
            <RotateCcw :size="14" />
            {{ workspace.base_image?.update_available ? 'Reset or update…' : 'Reset workspace…' }}
          </DropdownMenuItem>
          <DropdownMenuItem
            class="text-xs"
            variant="destructive"
            data-testid="workspace-chat-header-delete-workspace"
            :disabled="!actions.remove"
            @select="emit('delete-workspace')"
          >
            <Trash2 :size="14" />
            {{ workspace.status === 'delete_failed' ? 'Retry removal' : 'Delete workspace' }}
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>

      <SidePanelToggle
        :open="sidePanelOpen"
        :disabled="isTransitioning"
        @toggle="emit('toggle-side-panel')"
      />
    </div>
  </header>
</template>

<style scoped>
@media (prefers-reduced-motion: no-preference) {
  .chat-header-enter {
    animation: chat-header-in 200ms ease-out both;
  }

  .chat-header-enter-stagger > * {
    animation: chat-header-in 200ms ease-out both;
  }

  .chat-header-enter-stagger > *:nth-child(1) {
    animation-delay: 0ms;
  }

  .chat-header-enter-stagger > *:nth-child(2) {
    animation-delay: 40ms;
  }

  .chat-header-enter-stagger > *:nth-child(3) {
    animation-delay: 80ms;
  }

  .chat-header-enter-stagger > *:nth-child(4) {
    animation-delay: 120ms;
  }
}

@keyframes chat-header-in {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
