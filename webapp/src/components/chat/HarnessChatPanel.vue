<script setup lang="ts">
import { computed, onMounted, onUnmounted, provide, ref, toRef, watch } from 'vue'
import { harnessWorkspaceIdKey } from '@/lib/harnessWorkspaceContext'
import { pinHarnessPartDetailKey, requestHarnessPartDetailKey } from '@/lib/harnessPartDetail'
import { useRoute, useRouter } from 'vue-router'
import { useFileExplorerStore } from '@/stores/fileExplorer'
import { useHarnessStore } from '@/stores/harness'
import { useSkillStore } from '@/stores/skills'
import { useHarnessEvents } from '@/composables/useHarnessEvents'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import {
  buildComposerSheets,
  runNotice,
  type ContextSheetState,
  type NoticeSheetState,
} from '@opencuria/chat-core/composerSheets'
import { resolveSessionUsedTokens } from '@opencuria/chat-core/harnessUsage'
import { COMPOSER_MORPH_MS, consumeComposerTransition } from '@/lib/composerTransition'
import { armPromptTransition } from '@/lib/promptTransition'
import { useChatDropZone, useMentionMirror } from '@/composables/composer/useComposerHost'
import { scheduleNewChat } from '@/stores/scheduledChat'
import HarnessChatContainer from '@/components/chat/HarnessChatContainer.vue'
import HarnessChatInput from '@/components/chat/HarnessChatInput.vue'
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
const route = useRoute()
const router = useRouter()
const fileExplorer = useFileExplorerStore()
const skillStore = useSkillStore()

const sending = ref(false)
const resolving = ref(false)
const answeringQuestion = ref(false)
const composerMode = ref<HarnessSessionMode>('build')
const composerHarnessId = ref<HarnessId>('native')

const activeSession = computed(() => harness.activeSession)
/**
 * Deterministic per-turn streaming anchor: the running (not completed)
 * assistant of the busy session. The container matches by message id so
 * the cursor/Thinking render only on the fresh turn — never on the
 * previous answer.
 */
const streamingMessageId = computed(() => {
  if (activeSession.value?.status !== 'busy') return null
  const messages = harness.activeMessages
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i]
    if (
      message?.role === 'assistant' &&
      message.completed_at == null &&
      message.session_id === activeSession.value.id
    ) {
      return message.id
    }
  }
  return null
})

/** The open chat, or a new chat's prompt while the server creates the chat. */
const transcriptMessages = computed(() => {
  if (harness.activeSessionId) return harness.activeMessages
  const pending = harness.pendingPrompts[props.workspaceId]
  return pending ? [pending] : []
})

/** Skeleton only for the true initial workspace load (never over chat). */
const chatLoading = computed(() => harness.loading && transcriptMessages.value.length === 0)

const activeRequests = computed(() => harness.activePermissionRequests)
const activeQuestions = computed(() => harness.activeQuestionRequests)

/** `@` mention mirror from the chat input (renders as the topmost stack sheet). */

const contextOpen = ref(false)
const contextMetrics = ref<Pick<ContextSheetState, 'used' | 'limit' | 'percent'> | null>(null)

const contextUsage = computed(() => resolveSessionUsedTokens(harness.activeMessages))

const contextSheet = computed<ContextSheetState | null>(() => {
  if (!contextMetrics.value) return null
  const breakdown = contextUsage.value
  return {
    ...contextMetrics.value,
    promptTokens: breakdown.promptTokens,
    completionTokens: breakdown.completionTokens,
  }
})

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
    context: contextSheet.value,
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
/** True while the home → chat entrance animation plays. */
const entering = ref(false)

/**
 * FLIP-morph the composer from its armed home position (centered, narrower)
 * to the natural chat position (bottom, full width). Runs synchronously in
 * onMounted so the first paint already shows the transformed start state.
 */
function startComposerMorph(): void {
  const from = consumeComposerTransition()
  if (!from) return
  const card = composerMorphEl.value?.querySelector<HTMLElement>('[data-testid="composer-card"]')
  if (!card) return
  const target = card.getBoundingClientRect()
  const dx = from.left - target.left
  const dy = from.top - target.top
  const dw = from.width - target.width
  if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(dw) < 1) return
  entering.value = true
  const easing = 'cubic-bezier(0.22, 0.61, 0.21, 1)'
  card.style.transition = 'none'
  card.style.transform = `translate(${String(dx)}px, ${String(dy)}px)`
  card.style.width = `${String(from.width)}px`
  // Force reflow so the start state is applied before the transition begins.
  card.getBoundingClientRect()
  requestAnimationFrame(() => {
    card.style.transition = `transform ${String(COMPOSER_MORPH_MS)}ms ${easing}, width ${String(COMPOSER_MORPH_MS)}ms ${easing}`
    card.style.transform = ''
    card.style.width = ''
    window.setTimeout(() => {
      card.style.transition = ''
      entering.value = false
    }, COMPOSER_MORPH_MS + 60)
  })
}

function handleToggleContext(): void {
  contextOpen.value = !contextOpen.value
}

function handleCloseContext(): void {
  contextOpen.value = false
}

function handleCloseProcesses(): void {
  emit('close-processes')
}

function handleDismissNotice(messageId: string): void {
  void harness.dismissNotice(messageId)
}

function handleContextMetrics(
  metrics: Pick<ContextSheetState, 'used' | 'limit' | 'percent'>,
): void {
  contextMetrics.value = metrics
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
  startComposerMorph()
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

function applySessionQuery(): void {
  const sessionId = route.query['session']
  if (typeof sessionId !== 'string' || !sessionId) return
  if (harness.sessions.some((session) => session.id === sessionId)) {
    harness.setActiveSession(sessionId)
  }
}

function syncSessionQuery(sessionId: string | null): void {
  const current = typeof route.query['session'] === 'string' ? route.query['session'] : undefined
  if (sessionId) {
    if (current !== sessionId) {
      void router.replace({ query: { ...route.query, session: sessionId } })
    }
    return
  }
  if (!current) return
  if (harness.sessions.length === 0) return
  const nextQuery = { ...route.query }
  delete nextQuery['session']
  void router.replace({ query: nextQuery })
}

watch(
  () => route.query['session'],
  async (sessionId, _previous, onCleanup) => {
    if (typeof sessionId !== 'string' || !sessionId) return
    const run = new AbortController()
    onCleanup(() => {
      run.abort()
    })
    const workspaceId = props.workspaceId
    // Sidebar conversations can be newer than this workspace's session list.
    if (!harness.sessions.some((session) => session.id === sessionId)) {
      await harness.fetchSessions(workspaceId)
    }
    if (run.signal.aborted || props.workspaceId !== workspaceId) return
    applySessionQuery()
  },
  { immediate: true },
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
  armPromptTransition(
    composerMorphEl.value
      ?.querySelector('[data-testid="composer-textarea"]')
      ?.getBoundingClientRect(),
  )
}

/** Start a chat, steer the running turn or send a message; false when refused. */
async function submitDraft(draft: ComposerDraft, sessionId: string | null): Promise<boolean> {
  const { prompt, mode, model, skillIds, effort } = draft
  if (!sessionId) {
    const session = await harness.createSession(
      props.workspaceId,
      prompt,
      mode,
      model,
      skillIds,
      effort,
      draft.harnessId,
    )
    return session !== null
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
  const restored = await harness.abortSession(sessionId)
  // Stopping drops the queue server-side: put the unsent messages back.
  if (restored.length && harness.activeSessionId === sessionId && !isSubagentSession.value) {
    chatInputRef.value?.setPrompt(restored.join('\n\n'), { append: true })
  }
}

async function handleWithdrawSteer(steerId: string): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId) return
  const text = await harness.withdrawSteer(sessionId, steerId)
  if (text && harness.activeSessionId === sessionId) {
    chatInputRef.value?.setPrompt(text, { append: true, focus: true })
  }
}

async function handleSendScheduled(messageId: string): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId) return
  await harness.sendScheduledMessageNow(sessionId, messageId)
}

/** Withdraw a scheduled message back into the composer to edit it. */
async function handleWithdrawScheduled(messageId: string): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId) return
  const message = await harness.withdrawScheduledMessage(sessionId, messageId)
  if (message && harness.activeSessionId === sessionId) {
    chatInputRef.value?.setPrompt(message.content, {
      append: true,
      focus: true,
      skillIds: message.skillIds,
    })
  }
}

async function handleRescheduleScheduled(messageId: string, at: Date): Promise<void> {
  const sessionId = harness.activeSessionId
  if (!props.canPrompt || !sessionId) return
  await harness.rescheduleMessage(sessionId, messageId, at)
}

async function handleResolve(
  requestId: string,
  response: 'once' | 'always' | 'reject',
): Promise<void> {
  const request = activeRequests.value.find((item) => item.request_id === requestId)
  if (!props.canPrompt || !request) return
  resolving.value = true
  try {
    await harness.resolvePermission(request.session_id, request.request_id, response)
  } finally {
    resolving.value = false
  }
}

async function handleQuestionSubmit(requestId: string, answers: string[]): Promise<void> {
  const request = activeQuestions.value.find((item) => item.request_id === requestId)
  if (!props.canPrompt || !request) return
  answeringQuestion.value = true
  try {
    await harness.resolveQuestion(request.session_id, request.request_id, answers)
  } finally {
    answeringQuestion.value = false
  }
}

async function handleQuestionSkip(requestId: string): Promise<void> {
  const request = activeQuestions.value.find((item) => item.request_id === requestId)
  if (!props.canPrompt || !request) return
  answeringQuestion.value = true
  try {
    await harness.resolveQuestion(request.session_id, request.request_id, [], true)
  } finally {
    answeringQuestion.value = false
  }
}

function handleOpenSubtask(childSessionId: string): void {
  harness.setActiveSession(childSessionId)
  if (!harness.sessions.some((session) => session.id === childSessionId)) {
    void harness.fetchSessions(props.workspaceId)
  }
}

/** Stop the running session before an edit; false when it still runs afterwards. */
async function stopForEdit(sessionId: string): Promise<boolean> {
  const restored = await harness.abortSession(sessionId)
  // A failed stop is already reported; never rerun over a live run.
  if (harness.activeSessionId !== sessionId || sessionBusy.value) return false
  if (restored.length) chatInputRef.value?.setPrompt(restored.join('\n\n'), { append: true })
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
          @question-submit="handleQuestionSubmit"
          @question-skip="handleQuestionSkip"
          @resolve="handleResolve"
          @close-context="handleCloseContext"
          @close-processes="handleCloseProcesses"
          @dismiss-notice="handleDismissNotice"
          @withdraw-steer="handleWithdrawSteer"
          @send-scheduled="handleSendScheduled"
          @withdraw-scheduled="handleWithdrawScheduled"
          @reschedule-scheduled="handleRescheduleScheduled"
        />
        <HarnessChatInput
          ref="chatInputRef"
          class="min-w-0"
          :attached="composerSheets.length > 0"
          :disabled="inputDisabled"
          :sending="sending"
          :stoppable="inputStoppable"
          :stopping="stopping"
          :busy-message="busyMessage"
          :mode="composerMode"
          :harness-id="composerHarnessId"
          :engine-locked="Boolean(harness.activeSessionId)"
          :restore-last-selection="!harness.activeSessionId"
          :session-model="activeSession?.model"
          :model="harness.modelInput"
          :effort="harness.effortInput"
          :workspace-id="props.workspaceId"
          :session-id="harness.activeSessionId"
          :files="fileExplorer.tree"
          :skill-options="skillStore.skills"
          :context-used="contextUsage.used"
          :context-limit="contextUsage.limit"
          :context-open="contextOpen"
          :upload-drag="uploadDragState"
          mention-controlled
          :mention-active-index="mentionActiveIndex"
          @update:mode="composerMode = $event"
          @update:harness-id="composerHarnessId = $event"
          @update:model="harness.setComposerModel($event)"
          @update:effort="harness.setComposerEffort($event)"
          @send="handleSend"
          @schedule="handleSchedule"
          @stop="handleStop"
          @toggle-context="handleToggleContext"
          @context-metrics="handleContextMetrics"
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
      <HarnessChatInput
        :stop-only="true"
        :stoppable="inputStoppable"
        :stopping="stopping"
        :disabled="true"
        @stop="handleStop"
      />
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
