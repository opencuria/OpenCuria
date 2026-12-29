<script setup lang="ts">
/**
 * ChatHomeView — centered home screen (route `/`, name `home`).
 *
 * OpenWebUI-style placeholder layout: greeting + WorkspacePicker pill +
 * reused HarnessChatInput. Top right shows only the side-panel toggle
 * (no new chat / processes / overflow menu).
 * No polling: ChatSidebar handles live updates; a single
 * fetchWorkspaces() on mount is enough here.
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import OpenCuriaLogo from '@/components/branding/OpenCuriaLogo.vue'
import { lazyComponent } from '@/components/common/lazyComponent'
import HarnessChatInput from '@/components/chat/HarnessChatInput.vue'
import HarnessSheetStack from '@/components/chat/HarnessSheetStack.vue'
import SidePanelToggle from '@/components/chat/SidePanelToggle.vue'
import CreateWorkspaceDialog from '@/components/workspaces/CreateWorkspaceDialog.vue'
import WorkspacePicker from '@/components/workspaces/WorkspacePicker.vue'
import WorkspaceSetupCard from '@/components/workspaces/WorkspaceSetupCard.vue'
import {
  HOME_EXIT_MS,
  armComposerTransition,
  clearComposerTransition,
  prefersReducedMotion,
} from '@/lib/composerTransition'
import { armPromptTransition } from '@/lib/promptTransition'
import { STORED, readStored, removeStored, writeStored } from '@/lib/browserStorage'
import { buildComposerSheets } from '@opencuria/chat-core/composerSheets'
import { useChatDropZone, useMentionMirror } from '@/composables/composer/useComposerHost'
import { useSelectableSkills } from '@/composables/useSelectableSkills'
import { scheduleNewChat } from '@/stores/scheduledChat'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { Workspace, WorkspaceStatus } from '@opencuria/client/types/workspaces'
import { useAuthStore } from '@/stores/auth'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useHarnessStore } from '@/stores/harness'
import { useSidePanelStore } from '@/stores/sidePanel'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { useWorkspaceStore } from '@/stores/workspaces'
import { subscribeToWorkspace } from '@/services/socket'
import { newChatDraft, type ComposerDraft } from '@/components/chat/composerDraft'

const WorkspaceToolsSplit = lazyComponent(
  () => import('@/components/workspaces/WorkspaceToolsSplit.vue'),
)

const router = useRouter()
const authStore = useAuthStore()
const fileExplorer = useFileExplorerStore()
const harnessStore = useHarnessStore()
const sidePanelStore = useSidePanelStore()
const skillOptions = useSelectableSkills()
const unsentMessages = useUnsentMessageStore()
const workspaceStore = useWorkspaceStore()

const selectedWorkspaceId = ref<string | null>(null)
/** The selected workspace's new chat, as a key of its unsent messages. */
const chatKey = computed(() => newChatOf(selectedWorkspaceId.value ?? ''))
const sending = computed(() => unsentMessages.isSending(chatKey.value))
const sendingRows = computed(() => unsentMessages.sending[chatKey.value] ?? [])
const composerMode = ref<HarnessSessionMode>('build')
const composerHarnessId = ref<HarnessId>('native')
const createOpen = ref(false)
/** Workspace whose new chat is about to open. */
const leavingFor = ref<string | null>(null)
/** The new chat is there: this page only finishes its exit. */
const opening = ref(false)
/**
 * Drives the exit animation of the greeting block while sending. A server that
 * takes long gets the block back, to choose another workspace meanwhile.
 */
const leaving = computed(
  () =>
    leavingFor.value !== null &&
    leavingFor.value === selectedWorkspaceId.value &&
    sendingRows.value.length === 0,
)
const composerWrapRef = ref<HTMLElement | null>(null)
const homeChatInputRef = ref<{
  chooseMention: (candidate: MentionCandidate) => void
  uploadChatFiles: (files: File[] | FileList) => Promise<void>
} | null>(null)
const {
  mentionActive,
  mentionActiveIndex,
  mentionCandidates,
  handleMentionMirror,
  handleMentionSelect,
  handleMentionHover,
} = useMentionMirror(homeChatInputRef)

/**
 * Mention/slash mirror from the home input, rendered as the topmost
 * sheet — same component and look as the workspace chat panel.
 */

const composerSheets = computed(() =>
  buildComposerSheets({
    mention:
      mentionActive.value && mentionCandidates.value.length > 0
        ? { candidates: mentionCandidates.value, activeIndex: mentionActiveIndex.value }
        : null,
    sending: sendingRows.value,
  }),
)

let isMounted = true

/** Seed the explorer tree so `@` file search works like in the chat. */
let releaseHomeWorkspace: (() => void) | null = null

function cleanupHomeSocket(): void {
  releaseHomeWorkspace?.()
  releaseHomeWorkspace = null
}

function setupHomeFileSearch(workspaceId: string | null): void {
  if (!workspaceId) return
  cleanupHomeSocket()
  releaseHomeWorkspace = subscribeToWorkspace(workspaceId)
  // The split side-panel (when open) and composer share the root listing.
  // Avoid overlapping socket requests while retaining an initial root load.
  if (!fileExplorer.loadingPaths.has('/workspace')) {
    void fileExplorer.fetchDirectory(workspaceId, '/workspace')
  }
}

/** Home-column drop zone, as in the workspace chat; ignored until a workspace is ready. */
const {
  uploadDragState: homeUploadDragState,
  onDragEnter: onHomeDragEnter,
  onDragLeave: onHomeDragLeave,
  onDragOver: onHomeDragOver,
  onDrop: onHomeDrop,
} = useChatDropZone(
  () => canPrompt.value,
  (files) => void homeChatInputRef.value?.uploadChatFiles(files),
)

function isWorkspaceAvailable(workspace: {
  id: string
  status: WorkspaceStatus
  runner_online: boolean
  active_operation: string | null
  has_active_session: boolean
}): boolean {
  return workspaceStore.canUseWorkspace(workspace.id) && !workspace.has_active_session
}

/** The user's first name, else the start of their email address. */
const greetingName = computed(() => {
  const user = authStore.user
  if (!user) return ''
  return user.first_name.trim() || (user.email.split('@')[0]?.trim() ?? '')
})

const readyWorkspace = computed(() => {
  const workspace = workspaceStore.workspaces.find(
    (entry) => entry.id === selectedWorkspaceId.value,
  )
  if (workspace && workspaceStore.canUseWorkspace(workspace.id)) {
    return workspace
  }
  return null
})

const hasWorkspaces = computed(() => workspaceStore.workspaces.length > 0)
/** First-run guide, only once the list is known to be empty (no flash on reload). */
const showSetup = computed(
  () => workspaceStore.loaded && !workspaceStore.error && !hasWorkspaces.value,
)

const busyMessage = computed(() => {
  if (!selectedWorkspaceId.value) return 'Select a running workspace'
  const workspace = workspaceStore.workspaces.find(
    (entry) => entry.id === selectedWorkspaceId.value,
  )
  if (!workspace) return 'Select a running workspace'
  if (workspaceStore.isWorkspaceTransitioning(workspace.id))
    return workspaceStore.getWorkspaceTransitionLabel(workspace.id) ?? 'Workspace is busy…'
  if (workspace.status !== 'running' || !workspace.runner_online) {
    return 'Workspace is not ready — runner offline or stopped'
  }
  if (workspace.active_operation) {
    return workspaceStore.getWorkspaceTransitionLabel(workspace.id) ?? 'Workspace is busy…'
  }
  return ''
})

const inputDisabled = computed(() => opening.value || !readyWorkspace.value)
/** Without a workspace a text would belong nowhere; while one is away it can be written. */
const inputLocked = computed(() => opening.value || !selectedWorkspaceId.value)
const canPrompt = computed(() => readyWorkspace.value !== null)
const running = computed(() => workspaceStore.workspaceRuns(selectedWorkspaceId.value ?? ''))

function handleToggleSidePanel(): void {
  if (!running.value) return
  sidePanelStore.toggle()
}

function pickInitialWorkspace(): void {
  const workspaces = workspaceStore.workspaces
  if (!workspaces.length) {
    selectedWorkspaceId.value = null
    return
  }
  const stored = readStored(STORED.lastWorkspace)
  if (stored) {
    const storedWorkspace = workspaces.find((entry) => entry.id === stored)
    if (storedWorkspace && isWorkspaceAvailable(storedWorkspace)) {
      selectedWorkspaceId.value = stored
      return
    }
  }
  const firstAvailable = workspaces.find((entry) => isWorkspaceAvailable(entry))
  if (firstAvailable) {
    selectedWorkspaceId.value = firstAvailable.id
    return
  }
  const firstReady = workspaces.find((entry) => entry.status === 'running' && entry.runner_online)
  selectedWorkspaceId.value = firstReady?.id ?? workspaces[0]?.id ?? null
}

function persistSelection(id: string | null): void {
  if (id) {
    writeStored(STORED.lastWorkspace, id)
  } else {
    removeStored(STORED.lastWorkspace)
  }
}

function handleSelectionChange(id: string | null): void {
  selectedWorkspaceId.value = id
  persistSelection(id)
}

function handleCreatedWorkspace(id: string | null): void {
  if (!id) return
  void workspaceStore.fetchWorkspaces().then(() => {
    selectedWorkspaceId.value = id
    persistSelection(id)
  })
}

/** Where the prompt text sits now: the chat's first bubble flies up from here. */
function composerPromptRect(): DOMRect | undefined {
  return composerWrapRef.value
    ?.querySelector('[data-testid="composer-textarea"]')
    ?.getBoundingClientRect()
}

/**
 * Hand the composer rect to the chat view so it can FLIP-morph the composer
 * from this centered position to the bottom of the chat, then let the exit
 * animation finish before unmounting (the network wait usually covers it).
 */
async function handOffComposer(
  promptRect: DOMRect | undefined,
  sendStartedAt: number,
): Promise<void> {
  const card =
    composerWrapRef.value?.querySelector('[data-testid="composer-card"]') ?? composerWrapRef.value
  const rect = card?.getBoundingClientRect()
  if (rect) armComposerTransition(rect)
  armPromptTransition(promptRect)
  const remaining = HOME_EXIT_MS - (performance.now() - sendStartedAt)
  if (remaining > 0) {
    await new Promise((resolve) => setTimeout(resolve, remaining))
  }
}

/** Open the new chat, unless the user left this page during its exit animation. */
async function openChat(workspace: Workspace, sessionId: string): Promise<void> {
  if (!isMounted) {
    clearComposerTransition()
    return
  }
  // Seed the detail view so it renders immediately (no loading spinner);
  // the polling refresh merges fresh fields into it.
  workspaceStore.activeWorkspace = workspace
  const failure = await router.push({
    name: 'workspace-detail',
    params: { id: workspace.id },
    query: { session: sessionId },
  })
  if (failure) {
    // An aborted or cancelled navigation never mounts the chat: drop the
    // handoff so a later chat does not morph from this stale rect.
    clearComposerTransition()
  }
}

async function handleSend(draft: ComposerDraft): Promise<void> {
  const workspace = readyWorkspace.value
  if (!workspace) return
  const animate = !prefersReducedMotion()
  const sendStartedAt = performance.now()
  const promptRect = composerPromptRect()
  if (animate) leavingFor.value = workspace.id
  const session = await harnessStore.createSession(newChatDraft(workspace.id, draft))
  // The user may have gone elsewhere meanwhile; the chat is in the sidebar then.
  if (session && isMounted && harnessStore.activeSessionId === session.id) {
    opening.value = true
    if (animate) await handOffComposer(promptRect, sendStartedAt)
    await openChat(workspace, session.id)
    opening.value = false
  }
  if (leavingFor.value === workspace.id) leavingFor.value = null
}

/** "Send later" from home: a one-time scheduled task starts the chat. */
async function handleSchedule(draft: ComposerDraft, at: Date): Promise<void> {
  const workspace = readyWorkspace.value
  if (workspace) await scheduleNewChat(newChatDraft(workspace.id, draft), at)
}

onMounted(() => {
  if (hasWorkspaces.value) pickInitialWorkspace()
  else void workspaceStore.fetchWorkspaces()
})

onUnmounted(() => {
  isMounted = false
  cleanupHomeSocket()
})

// The list may arrive late, as while the server restarts.
watch(hasWorkspaces, (known) => {
  if (known && !selectedWorkspaceId.value) pickInitialWorkspace()
})

watch(
  () => selectedWorkspaceId.value,
  (next, prev) => {
    if (next === prev) return
    cleanupHomeSocket()
    setupHomeFileSearch(next)
  },
)
</script>

<template>
  <WorkspaceToolsSplit :workspace-id="selectedWorkspaceId ?? ''">
    <template #header>
      <header
        class="flex shrink-0 items-center justify-end px-1.5 pb-1 pt-2 sm:px-2.5"
        data-testid="chat-home-header"
      >
        <SidePanelToggle
          :open="sidePanelStore.isOpen"
          :disabled="!running"
          @toggle="handleToggleSidePanel"
        />
      </header>
    </template>

    <div
      class="flex min-h-0 flex-1 flex-col overflow-y-auto"
      data-testid="chat-home"
      @dragenter="onHomeDragEnter"
      @dragleave="onHomeDragLeave"
      @dragover="onHomeDragOver"
      @drop="onHomeDrop"
    >
      <div class="m-auto w-full max-w-3xl px-4 py-16 text-center sm:py-24">
        <div
          class="transition-all duration-200 ease-in"
          :class="leaving ? '-translate-y-2 opacity-0' : 'translate-y-0 opacity-100'"
          data-testid="chat-home-hero"
        >
          <div class="mb-4 flex justify-center">
            <OpenCuriaLogo icon-only motion="idle" alt="OpenCuria" class="size-16" />
          </div>

          <h1 class="text-2xl font-medium text-foreground" data-testid="chat-home-greeting">
            <template v-if="greetingName">How can I help, {{ greetingName }}?</template>
            <template v-else>How can I help?</template>
          </h1>

          <!-- Nothing to pick without workspaces; keep its space during the first load. -->
          <div
            v-if="!showSetup"
            class="mt-4 flex justify-center"
            :class="{ invisible: !workspaceStore.loaded }"
          >
            <WorkspacePicker
              :model-value="selectedWorkspaceId"
              @update:model-value="handleSelectionChange"
            />
          </div>
        </div>

        <!-- Same footprint as the composer, so its arrival does not shift the page. -->
        <div
          v-if="!workspaceStore.loaded && !hasWorkspaces"
          class="mt-6 px-3 pt-3 pb-2 sm:px-4 sm:pt-4"
          aria-label="Loading workspaces"
          data-testid="chat-home-loading"
        >
          <div class="h-[7.5rem] animate-pulse rounded-3xl bg-muted/50" />
        </div>

        <div v-else-if="showSetup" class="mt-8" data-testid="chat-home-empty">
          <WorkspaceSetupCard @create="createOpen = true" />
          <CreateWorkspaceDialog v-model:open="createOpen" @created="handleCreatedWorkspace">
            <span class="hidden" aria-hidden="true" />
          </CreateWorkspaceDialog>
        </div>

        <div v-else ref="composerWrapRef" class="mt-6">
          <div class="flex min-w-0 flex-1 flex-col text-left">
            <HarnessSheetStack
              :sheets="composerSheets"
              @mention-select="handleMentionSelect"
              @mention-hover="handleMentionHover"
            />
            <HarnessChatInput
              ref="homeChatInputRef"
              :session="{
                workspaceId: selectedWorkspaceId ?? undefined,
                sessionId: null,
                restoreLastSelection: true,
              }"
              :selection="{
                mode: composerMode,
                harnessId: composerHarnessId,
                model: harnessStore.modelInput,
                effort: harnessStore.effortInput,
              }"
              :files="fileExplorer.tree"
              :skill-options="skillOptions"
              :run="{
                disabled: inputDisabled,
                locked: inputLocked,
                sending,
                busyMessage: hasWorkspaces ? busyMessage : (workspaceStore.error ?? ''),
              }"
              :upload-drag="homeUploadDragState"
              :attached="composerSheets.length > 0"
              :mention-control="{ activeIndex: mentionActiveIndex }"
              class="text-left"
              data-testid="chat-home-composer"
              @update:mode="composerMode = $event"
              @update:harness-id="composerHarnessId = $event"
              @update:model="harnessStore.setComposerModel($event)"
              @update:effort="harnessStore.setComposerEffort($event)"
              @send="handleSend"
              @schedule="handleSchedule"
              @mention-change="
                (open, query, candidates, index) =>
                  handleMentionMirror(open, query, candidates, index)
              "
              @mention-select="handleMentionSelect"
            />
          </div>
        </div>
      </div>
    </div>
  </WorkspaceToolsSplit>
</template>
