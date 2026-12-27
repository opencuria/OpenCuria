<script setup lang="ts">
import { ref, computed, nextTick, onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useWorkspaceStore } from '@/stores/workspaces'
import { useHarnessStore } from '@/stores/harness'
import { useHarnessConversationStore } from '@/stores/harnessConversations'
import { useProcessesStore } from '@/stores/processes'
import { subscribeToWorkspace, onEvent, onReconnect } from '@/services/socket'
import { formatRelativeTime } from '@/lib/utils'
import { isComposerTransitionPending } from '@/lib/composerTransition'
import { resolveActiveChatTitle } from '@/lib/activeChatTitle'
import HarnessChatPanel from '@/components/chat/HarnessChatPanel.vue'
import WorkspaceChatHeader from '@/components/chat/WorkspaceChatHeader.vue'
import EditWorkspaceDialog from '@/components/workspaces/EditWorkspaceDialog.vue'
import WorkspaceImageInstanceDialog from '@/components/workspaces/WorkspaceImageInstanceDialog.vue'
import WorkspaceRecreateDialog from '@/components/workspaces/WorkspaceRecreateDialog.vue'
import WorkspaceToolsSplit from '@/components/workspaces/WorkspaceToolsSplit.vue'
import WorkspacePreviewsOnly from '@/components/workspaces/WorkspacePreviewsOnly.vue'
import { workspaceAllows } from '@opencuria/chat-core/workspaceAccess'
import LoadingSpinner from '@/components/common/LoadingSpinner.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import { Button } from '@/components/ui/button'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useRunnerStore } from '@/stores/runners'
import { ArrowLeft, Plus } from '@lucide/vue'

const route = useRoute()
const router = useRouter()
const workspaceStore = useWorkspaceStore()
const processesStore = useProcessesStore()
const sidePanelStore = useSidePanelStore()
const runnerStore = useRunnerStore()

const workspaceId = computed(() => {
  const id = route.params['id']
  return typeof id === 'string' ? id : ''
})
const workspace = computed(() => workspaceStore.activeWorkspace)
const renamingWorkspace = ref(false)
const processesOpen = ref(false)
const imageInstanceDialogOpen = ref(false)
const recreateDialogOpen = ref(false)
const editDialog = ref<{ show: () => Promise<void> } | null>(null)
/** The edit dialog focuses the storage size (opened from the full-disk hint). */
const editFocusesDisk = ref(false)
const confirmingRemove = ref(false)
/** Header entrance animation only when arriving from the home composer send. */
const animateEntrance = ref(isComposerTransitionPending())

const canPrompt = computed(() => workspaceStore.canUseWorkspace(workspaceId.value))
const running = computed(() => workspaceStore.workspaceRuns(workspaceId.value))
/** Members a workspace is shared with for previews only get its previews alone. */
const previewsOnly = computed(() =>
  workspace.value ? !workspaceAllows(workspace.value, 'use') : false,
)
const isRunnerOfflineState = computed(
  () => !workspace.value?.runner_online && workspace.value?.status !== 'deleted',
)
const workspaceTransitionLabel = computed(() =>
  workspaceStore.getWorkspaceTransitionLabel(workspaceId.value),
)
const autoStopCountdownLabel = computed(() =>
  workspace.value?.auto_stop_at
    ? `Stops ${formatRelativeTime(workspace.value.auto_stop_at)}`
    : null,
)
const navbarStatusLabel = computed(() => {
  if (!showImminentAutoStop.value || !autoStopCountdownLabel.value) return null
  return autoStopCountdownLabel.value
})
const showImminentAutoStop = computed(() => {
  if (!workspace.value?.auto_stop_at || workspace.value.status !== 'running') {
    return false
  }
  const remainingMs = new Date(workspace.value.auto_stop_at).getTime() - Date.now()
  return remainingMs > 0 && remainingMs <= 10 * 60 * 1000
})

const harnessStore = useHarnessStore()

const conversationStore = useHarnessConversationStore()
const activeChatTitle = computed(() =>
  resolveActiveChatTitle(
    harnessStore.activeSession,
    workspaceId.value,
    conversationStore.conversations,
  ),
)
const parentChat = computed(() => {
  const lineage = harnessStore.activeSessionLineage
  return lineage.length >= 2 ? lineage[lineage.length - 2] : null
})
const parentChatId = computed(
  () => parentChat.value?.id ?? harnessStore.activeSession?.parent_id ?? null,
)
const backToParentTitle = computed(() => {
  const title = parentChat.value?.title.trim()
  return title ? `Back to ${title}` : 'Back to parent chat'
})

function handleBackToParentChat(): void {
  if (parentChatId.value) harnessStore.setActiveSession(parentChatId.value)
}

function handleNewHarnessChat(): void {
  if (harnessStore.activeSessionId) harnessStore.setActiveSession(null)
  // The route may name a chat the server could not load yet.
  else void router.replace({ query: { ...route.query, session: undefined } })
}

async function openEditDialog(focusDisk: boolean): Promise<void> {
  editFocusesDisk.value = focusDisk
  // Resource limits come from the runner; load them before the form renders.
  if (!runnerStore.runners.length) await runnerStore.fetchRunners()
  await nextTick()
  await editDialog.value?.show()
}

function handleEditWorkspace(): Promise<void> {
  return openEditDialog(false)
}

function handleIncreaseDisk(): Promise<void> {
  return openEditDialog(true)
}

function handleDeleteWorkspace(): void {
  if (workspace.value) confirmingRemove.value = true
}

function confirmRemoveWorkspace(): void {
  if (workspace.value) void workspaceStore.removeWorkspace(workspace.value.id)
}

function handleStartWorkspace(): void {
  if (!workspace.value) return
  void workspaceStore.resumeWorkspace(workspace.value.id)
}

function handleStopWorkspace(): void {
  if (!workspace.value) return
  void workspaceStore.stopWorkspace(workspace.value.id)
}

const runningProcessCount = computed(() => processesStore.runningCountFor(workspaceId.value))
const isProcessesPanelVisible = computed(() => processesOpen.value && canPrompt.value)

function toggleProcessesPanel(): void {
  if (!canPrompt.value) return
  processesOpen.value = !processesOpen.value
  if (processesOpen.value) {
    void processesStore.fetchProcesses(workspaceId.value)
  }
}

// Socket.IO event cleanup functions
const cleanupFns: (() => void)[] = []

function setupSocketListeners(): void {
  const releaseSubscription = subscribeToWorkspace(workspaceId.value)
  cleanupFns.push(releaseSubscription)

  cleanupFns.push(
    onEvent('workspace:status_changed', (data) => {
      if (data.workspace_id === workspaceId.value) workspaceStore.handleStatusChanged(data)
    }),
  )

  cleanupFns.push(
    onEvent('workspace:operation_changed', (data) => {
      if (data.workspace_id === workspaceId.value) workspaceStore.handleOperationChanged(data)
    }),
  )

  cleanupFns.push(
    onEvent('workspace:sharing_changed', (data) => {
      if (data.workspace_id === workspaceId.value)
        void workspaceStore.fetchWorkspaceDetail(workspaceId.value)
    }),
  )

  cleanupFns.push(
    onEvent('workspace:error', (data) => {
      if (data.workspace_id === workspaceId.value) {
        workspaceStore.handleWorkspaceError(data.workspace_id, data.error)
      }
    }),
  )

  cleanupFns.push(
    onEvent('runner:offline', (data) => {
      if (data.workspace_id === workspaceId.value) {
        workspaceStore.updateWorkspaceRunnerOnline(data.workspace_id, false)
      }
    }),
  )

  cleanupFns.push(
    onEvent('runner:online', (data) => {
      if (data.workspace_id === workspaceId.value) {
        workspaceStore.updateWorkspaceRunnerOnline(data.workspace_id, true)
      }
    }),
  )

  cleanupFns.push(
    onReconnect(() => {
      void workspaceStore.fetchWorkspaceDetail(workspaceId.value)
      // The Preview tab follows the processes too.
      void processesStore.fetchProcesses(workspaceId.value, { live: processesOpen.value })
    }),
  )
  cleanupFns.push(
    onEvent('process:status_changed', (data) => {
      if (data.workspace_id === workspaceId.value) {
        void processesStore.handleStatusChanged(data)
      }
    }),
  )

  cleanupFns.push(
    onEvent('process:removed', (data) => {
      if (data.workspace_id === workspaceId.value) {
        processesStore.handleRemoved(data)
      }
    }),
  )
}

function cleanupSocket(): void {
  cleanupFns.forEach((fn) => {
    fn()
  })
  cleanupFns.length = 0
}

function reconcileOnVisible(): void {
  if (document.visibilityState !== 'visible') return
  void workspaceStore.fetchWorkspaceDetail(workspaceId.value)
  if (processesOpen.value) void processesStore.fetchProcesses(workspaceId.value, { live: true })
}

onMounted(() => {
  void workspaceStore.fetchWorkspaceDetail(workspaceId.value)
  setupSocketListeners()
  document.addEventListener('visibilitychange', reconcileOnVisible)
})

onUnmounted(() => {
  document.removeEventListener('visibilitychange', reconcileOnVisible)
  cleanupSocket()
  processesStore.reset()
  harnessStore.reset()
  workspaceStore.activeWorkspace = null
})

watch(workspaceId, (newId, oldId) => {
  if (newId !== oldId) {
    cleanupSocket()
    processesStore.clearWorkspace(oldId)
    processesOpen.value = false
    harnessStore.reset()
    void workspaceStore.fetchWorkspaceDetail(newId)
    setupSocketListeners()
  }
})

function goBack(): void {
  if (window.history.state?.back) {
    router.back()
  } else {
    void router.push('/workspaces')
  }
}

async function handleSaveWorkspaceName(name: string): Promise<void> {
  if (!workspace.value || workspaceTransitionLabel.value) return

  const trimmed = name.trim()
  if (!trimmed || trimmed === workspace.value.name) return

  renamingWorkspace.value = true
  await workspaceStore.renameWorkspace(workspace.value.id, trimmed)
  renamingWorkspace.value = false
}
</script>

<template>
  <div class="flex h-full min-h-0 flex-col">
    <!-- Loading state -->
    <div
      v-if="workspaceStore.loading && !workspace"
      class="flex-1 flex items-center justify-center"
    >
      <LoadingSpinner :size="24" />
    </div>

    <WorkspacePreviewsOnly v-else-if="workspace && previewsOnly" :workspace="workspace" />

    <WorkspaceToolsSplit v-else-if="workspace" :workspace-id="workspaceId">
      <template #chat-header>
        <Button
          v-if="parentChatId"
          variant="ghost"
          size="icon-sm"
          class="size-6 shrink-0"
          :title="backToParentTitle"
          :aria-label="backToParentTitle"
          data-testid="sidebar-chat-back-to-parent"
          @click="handleBackToParentChat"
          ><ArrowLeft :size="14"
        /></Button>
        <span class="min-w-0 flex-1 truncate" :title="activeChatTitle ?? 'New chat'">{{
          activeChatTitle || 'New chat'
        }}</span>
        <Button
          variant="ghost"
          size="icon-sm"
          class="size-6 shrink-0"
          title="New chat"
          aria-label="New chat"
          @click="handleNewHarnessChat"
          ><Plus :size="14"
        /></Button>
      </template>
      <template #header>
        <WorkspaceChatHeader
          :workspace="workspace"
          :active-chat-title="activeChatTitle"
          :chat-lineage="harnessStore.activeSessionLineage"
          :transition-label="workspaceTransitionLabel"
          :auto-stop-label="navbarStatusLabel"
          :runner-offline="isRunnerOfflineState"
          :side-panel-open="sidePanelStore.isOpen"
          :processes-active="isProcessesPanelVisible"
          :running-process-count="runningProcessCount"
          :can-prompt="canPrompt"
          :has-active-session="workspace.has_active_session"
          :animate-entrance="animateEntrance"
          @new-chat="handleNewHarnessChat"
          @open-session="harnessStore.setActiveSession($event)"
          @start-workspace="handleStartWorkspace"
          @stop-workspace="handleStopWorkspace"
          @save-workspace-name="handleSaveWorkspaceName"
          @edit-workspace="handleEditWorkspace"
          @toggle-side-panel="running && sidePanelStore.toggle()"
          @toggle-processes="toggleProcessesPanel"
          @capture-image="imageInstanceDialogOpen = true"
          @recreate-workspace="recreateDialogOpen = true"
          @increase-disk="handleIncreaseDisk"
          @delete-workspace="handleDeleteWorkspace"
        />
      </template>

      <HarnessChatPanel
        :workspace-id="workspaceId"
        :can-prompt="canPrompt"
        :processes-open="isProcessesPanelVisible"
        class="min-h-0 flex-1"
        @close-processes="processesOpen = false"
      />
    </WorkspaceToolsSplit>

    <!-- Error -->
    <div v-else-if="workspaceStore.error" class="flex-1 flex items-center justify-center">
      <div class="text-center">
        <p class="text-error mb-2">{{ workspaceStore.error }}</p>
        <Button variant="outline" @click="goBack"> Back </Button>
      </div>
    </div>
  </div>

  <WorkspaceImageInstanceDialog
    v-if="workspace && imageInstanceDialogOpen"
    :workspace="workspace"
    :open="imageInstanceDialogOpen"
    @update:open="imageInstanceDialogOpen = $event"
  />
  <WorkspaceRecreateDialog
    v-if="workspace && recreateDialogOpen"
    :workspace="workspace"
    :open="recreateDialogOpen"
    @update:open="recreateDialogOpen = $event"
  />
  <!-- Stays mounted: the closed dialog keeps its form in sync with the workspace. -->
  <EditWorkspaceDialog
    v-if="workspace"
    ref="editDialog"
    :workspace="workspace"
    hide-trigger
    :focus-disk="editFocusesDisk"
  />
  <ConfirmDialog
    v-model:open="confirmingRemove"
    title="Remove workspace?"
    description="Are you sure you want to remove this workspace? This action cannot be undone."
    confirm-label="Remove"
    test-id="remove-workspace"
    @confirm="confirmRemoveWorkspace"
  />
</template>
