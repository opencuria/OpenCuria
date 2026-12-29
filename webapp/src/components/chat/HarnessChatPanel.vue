<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref, toRef, watch } from 'vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { pinHarnessPartDetailKey, requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'
import { useHarnessEvents } from '@/composables/useHarnessEvents'
import { useChatContextSheet } from '@/composables/useChatContextSheet'
import { useChatGateActions } from '@/composables/useChatGateActions'
import { useChatQueueActions } from '@/composables/useChatQueueActions'
import { useChatTranscript } from '@/composables/useChatTranscript'
import { useSelectableSkills } from '@/composables/useSelectableSkills'
import { useSessionRouteQuery } from '@/composables/useSessionRouteQuery'
import { useComposerMorph } from '@/composables/composer/useComposerMorph'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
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
const skillOptions = useSelectableSkills()
const unsentMessages = useUnsentMessageStore()

const { awaited: awaitedChat, loadFailed: chatLoadFailed } = useSessionRouteQuery(
  () => props.workspaceId,
)
/** The open chat, or the one the route names while it is not loaded yet. */
const chatId = computed(() => harness.activeSessionId ?? awaitedChat.value)
/** The shown chat, or the workspace's new one, as a key of its unsent messages. */
const chatKey = computed(() => chatId.value ?? newChatOf(props.workspaceId))
/** The chat's last message is on its way; other chats and Stop do not wait for it. */
const sending = computed(() => unsentMessages.isSending(chatKey.value))
const composerMode = ref<HarnessSessionMode>('build')
const composerHarnessId = ref<HarnessId>('native')

const activeSession = computed(() => harness.activeSession)
const transcript = useChatTranscript(
  () => props.workspaceId,
  () => awaitedChat.value !== null,
)
const { streamingMessageId, messages: transcriptMessages } = transcript
const { loading: chatLoading, loadError: chatLoadError } = transcript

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
    // The transcript shows the first prompt of a new chat already.
    sending:
      chatId.value || !unsentMessages.firstPrompts[props.workspaceId]
        ? (unsentMessages.sending[chatKey.value] ?? [])
        : [],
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
  focus: () => void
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
const inputDisabled = computed(() => !props.canPrompt || awaitedChat.value !== null)
const inputStoppable = computed(() => props.canPrompt && activeSession.value?.status === 'busy')
const busyMessage = computed(() => {
  if (!props.canPrompt) return 'Workspace is not ready for prompts.'
  return chatLoadFailed.value
    ? 'This chat could not be loaded. It opens as soon as the server answers.'
    : undefined
})

const events = useHarnessEvents(() => props.workspaceId)

/** A run that finished while the tab was hidden is read once it is visible. */
function markReadWhenVisible(): void {
  harness.markViewedSessionRead()
}

async function loadSessions(): Promise<void> {
  await harness.fetchSessions(props.workspaceId)
  const sessionId = harness.activeSessionId
  if (sessionId) syncSessionComposer(sessionId)
  harness.setViewingSession(sessionId)
}

onMounted(() => {
  morph.start()
  events.connect()
  document.addEventListener('visibilitychange', markReadWhenVisible)
  void loadSessions()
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
    void loadSessions()
  },
)

function syncSessionComposer(sessionId: string): void {
  const session = harness.sessions.find((item) => item.id === sessionId)
  if (!session) return
  composerMode.value = session.mode
  composerHarnessId.value = session.harness_id
  harness.loadSessionIntoComposer(session.model, session.reasoning_effort)
}

function handleActiveSessionChanged(sessionId: string | null): void {
  harness.setViewingSession(sessionId)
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

/** Start a chat, steer the running turn or send a message. */
async function submitDraft(draft: ComposerDraft, sessionId: string | null): Promise<void> {
  const { prompt, mode, model, skillIds, effort } = draft
  const options = { mode, model, skillIds, reasoningEffort: effort }
  if (!sessionId) await harness.createSession(newChatDraft(props.workspaceId, draft))
  else if (activeSession.value?.status === 'busy')
    await harness.steerSession(sessionId, prompt, options)
  else await harness.sendMessage(sessionId, prompt, options)
}

async function handleSend(draft: ComposerDraft): Promise<void> {
  if (!props.canPrompt || isSubagentSession.value) return
  // The composer still shows the text: the prompt's bubble flies from it.
  armComposerMorph()
  await submitDraft(draft, harness.activeSessionId)
}

/**
 * "Send later": an open chat gets a scheduled message; a new chat becomes a
 * one-time scheduled task that starts it.
 */
async function handleSchedule(draft: ComposerDraft, at: Date): Promise<void> {
  if (!props.canPrompt || isSubagentSession.value) return
  const sessionId = harness.activeSessionId
  const { prompt, mode, model, skillIds, effort } = draft
  if (!sessionId) await scheduleNewChat(newChatDraft(props.workspaceId, draft), at)
  else
    await harness.scheduleMessage(sessionId, prompt, at, {
      mode,
      model,
      skillIds,
      reasoningEffort: effort,
    })
}

async function handleStop(): Promise<void> {
  const sessionId = harness.activeSessionId
  if (props.canPrompt && sessionId) await harness.abortSession(sessionId)
}

const queue = useChatQueueActions({
  canPrompt: () => props.canPrompt,
  focusComposer: () => {
    chatInputRef.value?.focus()
  },
})
const gates = useChatGateActions(() => props.canPrompt)
const { resolving, answeringQuestion } = gates

function handleOpenSubtask(childSessionId: string): void {
  harness.setActiveSession(childSessionId)
  if (!harness.sessions.some((session) => session.id === childSessionId)) {
    void harness.fetchSessions(props.workspaceId, true)
  }
}

function loadOlderMessages(): Promise<void> | null {
  return harness.activeSessionId ? harness.loadOlderMessages(harness.activeSessionId) : null
}

/** Rerun from an edited user message. */
async function handleEditMessage(
  messageId: string,
  text: string,
  selection?: { model: string; effort: string },
): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId || isSubagentSession.value) return
  await harness.editMessage(sessionId, messageId, text, {
    model: selection?.model,
    reasoningEffort: selection?.effort,
  })
}

/** Fork after an answer and open the new chat. */
async function handleForkMessage(messageId: string): Promise<void> {
  if (!props.canPrompt || !harness.activeSessionId || isSubagentSession.value) return
  await harness.forkSession(harness.activeSessionId, messageId)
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
      :key="chatId ?? 'new-session'"
      :messages="transcriptMessages"
      :loading="chatLoading"
      :load-error="chatLoadError"
      :streaming-message-id="streamingMessageId"
      :summary="activeSession?.status === 'idle' ? activeSession.summary : ''"
      :disabled="messageActionsDisabled"
      :busy="sessionBusy"
      :load-older="loadOlderMessages"
      class="min-h-0 flex-1"
      :class="entering ? 'chat-content-enter' : ''"
      @reload="chatId && harness.fetchParts(chatId)"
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
            locked: awaitedChat !== null,
            sending,
            stoppable: inputStoppable,
            stopping,
            busyMessage,
          }"
          :session="{
            workspaceId: props.workspaceId,
            sessionId: chatId,
            sessionModel: activeSession?.model,
            engineLocked: chatId !== null,
            restoreLastSelection: chatId === null,
          }"
          :selection="{
            mode: composerMode,
            harnessId: composerHarnessId,
            model: harness.modelInput,
            effort: harness.effortInput,
          }"
          :files="fileExplorer.tree"
          :skill-options="skillOptions"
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
