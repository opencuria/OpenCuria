<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref, toRef, watch } from 'vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { pinHarnessPartDetailKey, requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useHarnessStore } from '@/stores/harness'
import { useSkillStore } from '@/stores/skills'
import { useHarnessEvents } from '@/composables/useHarnessEvents'
import { useChatContextSheet } from '@/composables/useChatContextSheet'
import { useChatGateActions } from '@/composables/useChatGateActions'
import { useChatQueueActions } from '@/composables/useChatQueueActions'
import { useChatTranscript } from '@/composables/useChatTranscript'
import { useSessionRouteQuery } from '@/composables/useSessionRouteQuery'
import { useComposerMorph } from '@/composables/composer/useComposerMorph'
import type { HarnessId, HarnessSessionMode, HarnessSteer } from '@opencuria/chat-core/harness'
import { restoredDraft } from '@opencuria/chat-core/restoredDraft'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import {
  buildComposerSheets,
  runNotice,
  type NoticeSheetState,
} from '@opencuria/chat-core/composerSheets'
import { useChatDropZone, useMentionMirror } from '@/composables/composer/useComposerHost'
import { scheduleNewChat } from '@/stores/scheduledChat'
import HarnessChatContainer from '@/components/chat/HarnessChatContainer.vue'
import HarnessChatInput from '@/components/chat/HarnessChatInput.vue'
import ComposerStopButton from '@/components/chat/composer/ComposerStopButton.vue'
import HarnessSheetStack from '@/components/chat/HarnessSheetStack.vue'
import { newChatDraft, type ComposerDraft } from './composerDraft'

const props = defineProps<{
  workspaceId: string
  canPrompt?: boolean
  processesOpen?: boolean
}>()

const emit = defineEmits<{
  'close-processes': []
}>()

provide(harnessWorkspaceIdKey, toRef(props, 'workspaceId'))

const harness = useHarnessStore()
provide(requestHarnessPartDetailKey, (sessionId, partId) =>
  harness.fetchPartDetail(sessionId, partId),
)
provide(pinHarnessPartDetailKey, (sessionId, partId, pinned) => {
  harness.pinPartDetail(sessionId, partId, pinned)
})
const fileExplorer = useFileExplorerStore()
const skillStore = useSkillStore()

const sending = ref(false)
const composerMode = ref<HarnessSessionMode>('build')
const composerHarnessId = ref<HarnessId>('native')

const activeSession = computed(() => harness.activeSession)
const transcript = useChatTranscript(() => props.workspaceId)
const { streamingMessageId, messages: transcriptMessages, loading: chatLoading } = transcript

const activeRequests = computed(() => harness.activePermissionRequests)
const activeQuestions = computed(() => harness.activeQuestionRequests)

/** `@` mention mirror from the chat input (renders as the topmost stack sheet). */

const contextSheet = useChatContextSheet()
const { open: contextOpen, usage: contextUsage } = contextSheet

const activeNotice = computed<NoticeSheetState | null>(() =>
  runNotice(harness.activeMessages, harness.dismissedNoticeIds),
)

const composerSheets = computed(() =>
  buildComposerSheets({
    mention:
      mentionActive.value && mentionCandidates.value.length > 0
        ? { candidates: mentionCandidates.value, activeIndex: mentionActiveIndex.value }
        : null,
    questions: activeQuestions.value,
    permissions: activeRequests.value,
    queue: harness.activeQueuedSteers,
    scheduled: harness.activeScheduledMessages,
    notice: activeNotice.value,
    todos: harness.activeTodos,
    processesOpen: props.processesOpen,
    contextOpen: contextOpen.value,
    context: contextSheet.sheet.value,
  }),
)

const chatInputRef = ref<{
  chooseMention: (candidate: MentionCandidate) => void
  setPrompt: (
    text: string,
    options?: { append?: boolean; focus?: boolean; skillIds?: string[] },
  ) => void
  uploadChatFiles: (files: File[] | FileList) => Promise<void>
} | null>(null)
const {
  mentionActive,
  mentionActiveIndex,
  mentionCandidates,
  handleMentionMirror,
  handleMentionSelect,
  handleMentionHover,
} = useMentionMirror(chatInputRef)

/**
 * Chat-wide drop zone over history and composer. A running session still
 * accepts uploads because its composer steers the run.
 */
const dropEnabled = computed(() => !inputDisabled.value && !isSubagentSession.value)
const {
  uploadDragState,
  onDragEnter: onChatDragEnter,
  onDragLeave: onChatDragLeave,
  onDragOver: onChatDragOver,
  onDrop: onChatDrop,
} = useChatDropZone(
  () => dropEnabled.value,
  (files) => void chatInputRef.value?.uploadChatFiles(files),
)

/** Composer section container, used to locate the FLIP morph anchor card. */
const composerMorphEl = ref<HTMLElement | null>(null)
const morph = useComposerMorph(composerMorphEl)
const entering = morph.entering

function handleCloseProcesses(): void {
  emit('close-processes')
}

function handleDismissNotice(messageId: string): void {
  void harness.dismissNotice(messageId)
}

const isSubagentSession = computed(() => Boolean(activeSession.value?.parent_id))

/** No message edit/fork without prompt access or inside a subagent session. */
const messageActionsDisabled = computed(() => !props.canPrompt || isSubagentSession.value)
/** A running session hides fork; edit stays available and stops the run first. */
const sessionBusy = computed(() => activeSession.value?.status === 'busy')
const stopping = computed(() =>
  Boolean(harness.activeSessionId && harness.stoppingSessionIds.includes(harness.activeSessionId)),
)

/** A running session keeps its composer: new messages steer the run. */
const inputDisabled = computed(() => !props.canPrompt)
const inputStoppable = computed(() => props.canPrompt && activeSession.value?.status === 'busy')
const busyMessage = computed(() =>
  props.canPrompt ? undefined : 'Workspace is not ready for prompts.',
)

const events = useHarnessEvents(() => props.workspaceId)

/** A run that finished while the tab was hidden is read once it is visible. */
function markReadWhenVisible(): void {
  harness.markViewedSessionRead()
}

onMounted(() => {
  morph.start()
  events.connect()
  document.addEventListener('visibilitychange', markReadWhenVisible)
  void harness.fetchSessions(props.workspaceId).then(() => {
    applySessionQuery()
    const sessionId = harness.activeSessionId
    if (sessionId) syncSessionComposer(sessionId)
    harness.setViewingSession(sessionId)
  })
  void skillStore.fetchSkills()
})

onUnmounted(() => {
  document.removeEventListener('visibilitychange', markReadWhenVisible)
  harness.setViewingSession(null)
  events.disconnect()
})

watch(
  () => props.workspaceId,
  (next, prev) => {
    if (next === prev) return
    events.disconnect()
    events.connect()
    void harness.fetchSessions(next).then(() => {
      applySessionQuery()
      const sessionId = harness.activeSessionId
      if (sessionId) syncSessionComposer(sessionId)
      harness.setViewingSession(sessionId)
    })
  },
)

const { applySessionQuery, syncSessionQuery } = useSessionRouteQuery(() => props.workspaceId)

function syncSessionComposer(sessionId: string): void {
  const session = harness.sessions.find((item) => item.id === sessionId)
  if (!session) return
  composerMode.value = session.mode
  composerHarnessId.value = session.harness_id
  harness.loadSessionIntoComposer(session.model, session.reasoning_effort)
}

function handleActiveSessionChanged(sessionId: string | null): void {
  harness.setViewingSession(sessionId)
  syncSessionQuery(sessionId)
  if (!sessionId) {
    composerMode.value = 'build'
    composerHarnessId.value = 'native'
    harness.loadSessionIntoComposer('', '')
    return
  }
  void harness.fetchParts(sessionId)
  void harness.fetchTodos(sessionId)
  syncSessionComposer(sessionId)
}

watch(() => harness.activeSessionId, handleActiveSessionChanged, { immediate: true })

watch(
  () => {
    const session = harness.sessions.find((item) => item.id === harness.activeSessionId)
    return session
      ? [session.id, session.harness_id, session.mode, session.model, session.reasoning_effort]
      : [harness.activeSessionId, '', '', '', '']
  },
  ([sessionId]) => {
    if (sessionId) syncSessionComposer(sessionId)
  },
)

watch(
  () => harness.activeSession?.status,
  (status) => {
    if (status && harness.activeSessionId) syncSessionComposer(harness.activeSessionId)
  },
)

watch(composerMode, async (mode, prev) => {
  if (!harness.activeSessionId || mode === prev) return
  const session = harness.activeSession
  if (!session || session.status === 'busy' || session.mode === mode) return
  await harness.updateSessionMode(harness.activeSessionId, mode)
})

/** Fly the prompt's bubble from the composer; a steer goes to the queue instead. */
function armComposerMorph(): void {
  if (activeSession.value?.status === 'busy') return
  morph.armPrompt()
}

/** Start a chat, steer the running turn or send a message; false when refused. */
async function submitDraft(draft: ComposerDraft, sessionId: string | null): Promise<boolean> {
  const { prompt, mode, model, skillIds, effort } = draft
  if (!sessionId) {
    return (await harness.createSession(newChatDraft(props.workspaceId, draft))) !== null
  }
  const options = { mode, model, skillIds, reasoningEffort: effort }
  if (activeSession.value?.status === 'busy') {
    return harness.steerSession(sessionId, prompt, options)
  }
  return harness.sendMessage(sessionId, prompt, options)
}

async function handleSend(draft: ComposerDraft): Promise<void> {
  if (!props.canPrompt || isSubagentSession.value) return
  sending.value = true
  try {
    const workspaceId = props.workspaceId
    const sessionId = harness.activeSessionId
    // The composer still shows the text: the prompt's bubble flies from it.
    armComposerMorph()
    const accepted = await submitDraft(draft, sessionId)
    if (!accepted) restoreDraft(draft.prompt, draft.skillIds, sessionId, workspaceId)
  } finally {
    sending.value = false
  }
}

/**
 * "Send later": an open chat gets a scheduled message; a new chat becomes a
 * one-time scheduled task that starts it.
 */
async function handleSchedule(draft: ComposerDraft, at: Date): Promise<void> {
  if (!props.canPrompt || isSubagentSession.value) return
  sending.value = true
  try {
    const workspaceId = props.workspaceId
    const sessionId = harness.activeSessionId
    const { prompt, mode, model, skillIds, effort } = draft
    const accepted = sessionId
      ? await harness.scheduleMessage(sessionId, prompt, at, {
          mode,
          model,
          skillIds,
          reasoningEffort: effort,
        })
      : await scheduleNewChat(newChatDraft(workspaceId, draft), at)
    if (!accepted) restoreDraft(prompt, skillIds, sessionId, workspaceId)
  } finally {
    sending.value = false
  }
}

/**
 * The composer already cleared itself: give a failed draft back unless the
 * user moved on to another chat meanwhile.
 */
function restoreDraft(
  prompt: string,
  skillIds: string[],
  sessionId: string | null,
  workspaceId: string,
): void {
  if (harness.activeSessionId === sessionId && props.workspaceId === workspaceId) {
    chatInputRef.value?.setPrompt(prompt, { append: true, skillIds })
  }
}

async function handleStop(): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId) return
  const unsent = await harness.abortSession(sessionId)
  if (harness.activeSessionId === sessionId && !isSubagentSession.value) restoreSteers(unsent)
}

/** Stopping drops the queue server-side: put the unsent messages back. */
function restoreSteers(steers: HarnessSteer[]): void {
  if (!steers.length) return
  const { text, skillIds } = restoredDraft(steers)
  chatInputRef.value?.setPrompt(text, { append: true, skillIds })
}

const queue = useChatQueueActions({
  canPrompt: () => props.canPrompt,
  restore: (text, options) => {
    chatInputRef.value?.setPrompt(text, options)
  },
})
const gates = useChatGateActions(() => props.canPrompt)
const { resolving, answeringQuestion } = gates

function handleOpenSubtask(childSessionId: string): void {
  harness.setActiveSession(childSessionId)
  if (!harness.sessions.some((session) => session.id === childSessionId)) {
    void harness.fetchSessions(props.workspaceId)
  }
}

function loadOlderMessages(): Promise<void> | null {
  return harness.activeSessionId ? harness.loadOlderMessages(harness.activeSessionId) : null
}

/** Stop the running session before an edit; false when it still runs afterwards. */
async function stopForEdit(sessionId: string): Promise<boolean> {
  const unsent = await harness.abortSession(sessionId)
  // A failed stop is already reported; never rerun over a live run.
  if (harness.activeSessionId !== sessionId || sessionBusy.value) return false
  restoreSteers(unsent)
  return true
}

/**
 * Rerun from an edited user message. A running session is stopped first (the
 * edit card already confirmed discarding it); like Stop, unsent queued steers
 * go back to the composer.
 */
async function handleEditMessage(
  messageId: string,
  text: string,
  selection?: { model: string; effort: string },
): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId || isSubagentSession.value) return
  if (sessionBusy.value && !(await stopForEdit(sessionId))) return
  await harness.editMessage(sessionId, messageId, text, {
    model: selection?.model,
    reasoningEffort: selection?.effort,
  })
}

/** Fork after an answer and open the new chat with an empty composer. */
async function handleForkMessage(messageId: string): Promise<void> {
  if (!props.canPrompt || !harness.activeSessionId || isSubagentSession.value) return
  const result = await harness.forkSession(harness.activeSessionId, messageId)
  if (!result) return
  chatInputRef.value?.setPrompt('')
}
</script>

<template>
  <div
    class="flex h-full min-h-0 w-full flex-col overflow-x-hidden"
    data-testid="harness-chat-dropzone"
    @dragenter="onChatDragEnter"
    @dragleave="onChatDragLeave"
    @dragover="onChatDragOver"
    @drop="onChatDrop"
  >
    <HarnessChatContainer
      :key="harness.activeSessionId ?? 'new-session'"
      :messages="transcriptMessages"
      :loading="chatLoading"
      :streaming-message-id="streamingMessageId"
      :summary="activeSession?.status === 'idle' ? activeSession.summary : ''"
      :disabled="messageActionsDisabled"
      :busy="sessionBusy"
      :load-older="loadOlderMessages"
      class="min-h-0 flex-1"
      :class="entering ? 'chat-content-enter' : ''"
      @open-subtask="handleOpenSubtask"
      @edit="handleEditMessage"
      @fork="handleForkMessage"
    />
    <div
      v-if="!isSubagentSession"
      ref="composerMorphEl"
      class="relative z-10 flex min-w-0 shrink-0 overflow-x-hidden"
    >
      <div class="flex min-w-0 flex-1 flex-col">
        <HarnessSheetStack
          :sheets="composerSheets"
          :question-submitting="answeringQuestion || !canPrompt"
          :permission-resolving="resolving || !canPrompt"
          :scheduled-send-disabled="!canPrompt"
          @mention-select="handleMentionSelect"
          @mention-hover="handleMentionHover"
          @question-submit="gates.submitQuestion"
          @question-skip="gates.skipQuestion"
          @resolve="gates.resolvePermission"
          @close-context="contextSheet.close"
          @close-processes="handleCloseProcesses"
          @dismiss-notice="handleDismissNotice"
          @withdraw-steer="queue.withdrawSteer"
          @send-scheduled="queue.sendScheduled"
          @withdraw-scheduled="queue.withdrawScheduled"
          @reschedule-scheduled="queue.rescheduleScheduled"
        />
        <HarnessChatInput
          ref="chatInputRef"
          class="min-w-0"
          :attached="composerSheets.length > 0"
          :run="{
            disabled: inputDisabled,
            sending,
            stoppable: inputStoppable,
            stopping,
            busyMessage,
          }"
          :session="{
            workspaceId: props.workspaceId,
            sessionId: harness.activeSessionId,
            sessionModel: activeSession?.model,
            engineLocked: Boolean(harness.activeSessionId),
            restoreLastSelection: !harness.activeSessionId,
          }"
          :selection="{
            mode: composerMode,
            harnessId: composerHarnessId,
            model: harness.modelInput,
            effort: harness.effortInput,
          }"
          :files="fileExplorer.tree"
          :skill-options="skillStore.skills"
          :context="{ used: contextUsage.used, limit: contextUsage.limit, open: contextOpen }"
          :upload-drag="uploadDragState"
          :mention-control="{ activeIndex: mentionActiveIndex }"
          @update:mode="composerMode = $event"
          @update:harness-id="composerHarnessId = $event"
          @update:model="harness.setComposerModel($event)"
          @update:effort="harness.setComposerEffort($event)"
          @send="handleSend"
          @schedule="handleSchedule"
          @stop="handleStop"
          @toggle-context="contextSheet.toggle"
          @context-metrics="contextSheet.setMetrics"
          @mention-change="
            (open, query, candidates, index) => handleMentionMirror(open, query, candidates, index)
          "
          @mention-select="handleMentionSelect"
        />
      </div>
    </div>
    <div
      v-else-if="inputStoppable"
      class="relative z-10 flex min-w-0 shrink-0 justify-end overflow-x-hidden"
    >
      <div class="flex justify-end px-3 pb-2 sm:px-4">
        <ComposerStopButton
          :can-stop="inputStoppable && !stopping"
          :stopping="stopping"
          @stop="handleStop"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
@media (prefers-reduced-motion: no-preference) {
  .chat-content-enter {
    animation: chat-content-in 220ms ease-out 60ms both;
  }
}

@keyframes chat-content-in {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
