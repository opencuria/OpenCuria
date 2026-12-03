<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { ComponentPublicInstance, Ref } from 'vue'
import { Button } from '@/components/ui/button'
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover'
import VoiceInputControl from '@/components/chat/VoiceInputControl.vue'
import ComposerRichEditor from '@/components/chat/ComposerRichEditor.vue'
import HarnessMentionImages from '@/components/chat/HarnessMentionImages.vue'
import HarnessMentionSheet from '@/components/chat/HarnessMentionSheet.vue'
import ComposerContextRing from '@/components/chat/composer/ComposerContextRing.vue'
import ComposerModeMenu from '@/components/chat/composer/ComposerModeMenu.vue'
import ComposerSendButton from '@/components/chat/composer/ComposerSendButton.vue'
import ComposerStopButton from '@/components/chat/composer/ComposerStopButton.vue'
import { appendDictation } from '@opencuria/chat-core/voiceInput'
import { imageMentionTokens, removeComposerToken } from '@opencuria/chat-core/composerTokens'
import { BookText, Loader2, Paperclip, X } from '@lucide/vue'
import type { HarnessId, HarnessSessionMode } from '@opencuria/chat-core/harness'
import type { FileNode } from '@/types'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import { isNewChatModelMissing, resolveCatalogModel } from '@opencuria/chat-core/harnessModels'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { useChatInputCache } from '@/composables/useChatInputCache'
import { useComposerMentions } from '@/composables/composer/useComposerMentions'
import { openProviderSettings, useComposerModels } from '@/composables/composer/useComposerModels'
import { useComposerUploads } from '@/composables/composer/useComposerUploads'
import ModelPicker from '@/components/common/ModelPicker.vue'
import { useHarnessStore } from '@/stores/harness'

/** External drag state mirrored from the surrounding drop zone (chat history
 * or home view). Renders a subtle highlight on the composer card only —
 * there is no full-area overlay. Drop handling lives in the parent, which
 * forwards files via the exposed `uploadChatFiles`. */
interface ChatUploadDragState {
  active: boolean
  uploading: boolean
}

const props = defineProps<{
  /** Composer fully locked (e.g. workspace not ready for prompts). */
  disabled?: boolean | undefined
  sending?: boolean | undefined
  /**
   * A run is active. The composer stays editable and sends steer the running
   * turn; an empty composer shows Stop, typed text shows Send plus a compact
   * Stop. Model/mode pickers lock because they only apply at run start.
   */
  stoppable?: boolean | undefined
  stopping?: boolean | undefined
  /** Reason the composer is unavailable (shown below the card). */
  busyMessage?: string | undefined
  workspaceId?: string | undefined
  sessionId?: string | null | undefined
  files?: FileNode[] | undefined
  model?: string | undefined
  effort?: string | undefined
  mode?: HarnessSessionMode | undefined
  harnessId?: HarnessId | undefined
  engineLocked?: boolean | undefined
  /** New-chat surfaces opt in; existing sessions and task editors keep their selection. */
  restoreLastSelection?: boolean | undefined
  /** Persisted session model, never the editable composer selection. */
  sessionModel?: string | undefined
  skillOptions?: SelectableSkill[] | undefined
  /**
   * External mention navigation state mirrored from the parent sheet stack.
   * When `mentionControlled` is true the input renders no popup itself and
   * emits `mention-select` instead of inserting candidates directly.
   */
  mentionControlled?: boolean | undefined
  mentionActiveIndex?: number | undefined
  /**
   * True when a composer sheet is rendered directly above the input. Removes
   * the wrapper top padding so the sheet sits flush on the input card.
   */
  attached?: boolean | undefined
  contextUsed?: number | undefined
  contextLimit?: number | undefined
  contextOpen?: boolean | undefined
  uploadDrag?: ChatUploadDragState | undefined
  /** Scheduled-task editor uses the shared composer without chat-only state. */
  variant?: 'chat' | 'scheduled-task' | undefined
  /** Subagent transcript: render only the stop control, with no composer. */
  stopOnly?: boolean | undefined
  prompt?: string | undefined
  skillIds?: string[] | undefined
  filesAvailable?: boolean | undefined
  promptError?: string | undefined
  resetKey?: string | number | undefined
}>()

const emit = defineEmits<{
  send: [
    prompt: string,
    mode: HarnessSessionMode,
    model: string,
    skillIds: string[],
    effort: string,
    harnessId: HarnessId,
  ]
  /** "Send later": the same draft as `send`, delivered at `at`. */
  schedule: [
    prompt: string,
    mode: HarnessSessionMode,
    model: string,
    skillIds: string[],
    effort: string,
    harnessId: HarnessId,
    at: Date,
  ]
  stop: []
  'update:model': [value: string]
  'update:effort': [value: string]
  'update:mode': [value: HarnessSessionMode]
  'update:harnessId': [value: HarnessId]
  'update:prompt': [value: string]
  'update:skillIds': [value: string[]]
  uploading: [value: boolean]
  /** Emitted on every textarea change so the parent can mirror `@`/`/` state into the sheet stack. */
  'mention-change': [open: boolean, query: string, candidates: MentionCandidate[], index: number]
  /** Emitted when the user picks a mention candidate from the sheet stack. */
  'mention-select': [candidate: MentionCandidate]
  'toggle-context': []
  'context-metrics': [metrics: { used: number; limit: number; percent: number }]
}>()

const isScheduledTask = computed(() => props.variant === 'scheduled-task')
const prompt = ref(props.prompt ?? '')
/** Voice capture replaces the toolbar and blocks sending until it settles. */
const voiceBusy = ref(false)
function insertDictation(text: string, path?: string, send = false): void {
  prompt.value = appendDictation(prompt.value, text, path)
  saveToCache(prompt.value)
  // The busy flag clears in the same flush; sending earlier would be rejected.
  void nextTick(() => {
    if (send) handleSend()
    resizeTextarea()
    focusTextarea()
  })
}
const textareaRef = ref<InstanceType<typeof ComposerRichEditor> | null>(null)
const imageTokens = computed(() => imageMentionTokens(prompt.value))
function removeImageToken(start: number, end: number): void {
  const next = removeComposerToken(prompt.value, start, end)
  prompt.value = next.text
  void nextTick(() => {
    textareaRef.value?.focus()
    textareaRef.value?.setCursor(next.cursor)
  })
}
const harness = useHarnessStore()
const selectedSkillIds = ref<string[]>([...(props.skillIds ?? [])])

const { loadFromCache, saveToCache, clearCache } = useChatInputCache(
  () => props.workspaceId || '',
  () => props.sessionId,
  () => localHarnessId.value,
)

const models = useComposerModels(
  props,
  isScheduledTask,
  {
    prompt,
    load: () => loadFromCache(),
    save: (text) => {
      saveToCache(text)
    },
    clear: () => {
      clearCache()
    },
  },
  {
    model: (value) => {
      emit('update:model', value)
    },
    effort: (value) => {
      emit('update:effort', value)
    },
    mode: (value) => {
      emit('update:mode', value)
    },
    harnessId: (value) => {
      emit('update:harnessId', value)
    },
  },
)
const {
  localMode,
  localHarnessId,
  localModel,
  localEffort,
  catalog,
  engines,
  engineUnavailable,
  recentEntries,
  recentModels,
  modelLoading,
  providerMissing,
  harnessLabel,
  setHarnessMode,
  toggleMode,
  setModel,
  setEffort,
} = models

const selectedSkills = computed(() =>
  (props.skillOptions ?? []).filter((skill) => selectedSkillIds.value.includes(skill.id)),
)

const hasText = computed(() => prompt.value.trim().length > 0)
/** A new chat cannot start without a model; the backend would refuse it. */
const modelMissing = computed(
  () =>
    !isScheduledTask.value &&
    !props.sessionId &&
    !props.stoppable &&
    !props.stopping &&
    isNewChatModelMissing(localHarnessId.value, localModel.value),
)
const canSend = computed(
  () =>
    hasText.value &&
    !voiceBusy.value &&
    !props.disabled &&
    !props.sending &&
    !props.stopping &&
    !modelMissing.value,
)
const canStop = computed(() => Boolean(props.stoppable) && !props.sending && !props.stopping)
/** A run is active in a chat composer: sends steer it instead of starting one. */
const steering = computed(
  () => Boolean(props.stoppable || props.stopping) && !isScheduledTask.value,
)
/** Empty composer while steering: the primary action is Stop. */
const primaryIsStop = computed(() => steering.value && !hasText.value)
const sendTitle = computed(() =>
  steering.value ? 'Steer the agent' : modelMissing.value ? 'Choose a model first' : 'Send',
)
const pickersLocked = computed(() => Boolean(props.disabled) || steering.value)
const composerPlaceholder = computed(() => {
  if (isScheduledTask.value) {
    return 'Describe the work… Use / for skills and @ for context'
  }
  return steering.value ? 'Steer the agent…' : 'Plan or Build, / for skills, @ for context'
})
const canManageFiles = computed(
  () =>
    !props.disabled &&
    !props.sending &&
    Boolean(props.workspaceId) &&
    (!isScheduledTask.value || props.filesAvailable !== false),
)

const mentions = useComposerMentions(props, {
  isScheduledTask,
  steering,
  editor: textareaRef,
  prompt,
  addSkill,
  submit: handleSend,
  onChange: (open, query, candidates, index) => {
    emit('mention-change', open, query, candidates, index)
  },
  onSelect: (candidate) => {
    emit('mention-select', candidate)
  },
})
const {
  mentionIndex,
  composerKind,
  activeListboxId,
  activeOptionId,
  suggestionOpen,
  suggestionAnchor,
  suggestionMaxHeight,
  clampSuggestionIntoViewport,
  mentionCandidates,
  mentionPopupCandidates,
  requestMentionSelect,
  closeComposerQuery,
  chooseMention,
  onPromptKeydown,
  onSuggestionOpenChange,
} = mentions

const uploads = useComposerUploads({
  workspaceId: () => props.workspaceId,
  isScheduledTask,
  canManageFiles,
  prompt,
  persistPrompt: () => {
    if (isScheduledTask.value) emit('update:prompt', prompt.value)
    else saveToCache(prompt.value)
  },
  onUploading: (value) => {
    emit('uploading', value)
  },
  resizeTextarea,
  focusTextarea,
})
const {
  fileInputRef,
  isUploading,
  invalidateUploads,
  uploadChatFiles,
  triggerFileUpload,
  handleFileInput,
  handleComposerDrop,
  handleComposerDragOver,
} = uploads

const contextLimit = computed(() => {
  if (props.contextLimit && props.contextLimit > 0) return props.contextLimit
  const catalogModel = resolveCatalogModel(catalog.value, localModel.value)
  return catalogModel?.context_length ?? (localHarnessId.value === 'claude' ? 200_000 : 0)
})

const contextUsed = computed(() => Math.max(0, props.contextUsed ?? 0))

const contextPercent = computed(() => {
  if (contextLimit.value <= 0) return 0
  return Math.round((contextUsed.value / contextLimit.value) * 100)
})

watch(
  [contextUsed, contextLimit, contextPercent],
  () => {
    emit('context-metrics', {
      used: contextUsed.value,
      limit: contextLimit.value,
      percent: contextPercent.value,
    })
  },
  { immediate: true },
)

onMounted(() => {
  if (props.stopOnly) return
  if (!isScheduledTask.value) {
    const cached = loadFromCache()
    if (cached) prompt.value = cached
  }
  models.start()
  void nextTick(() => {
    resizeTextarea()
    observeTextareaResize()
  })
})

onBeforeUnmount(() => {
  models.dispose()
  uploads.dispose()
  if (!isScheduledTask.value && !props.stopOnly) saveToCache(prompt.value)
  textareaResizeObserver?.disconnect()
  textareaResizeObserver = null
  mentions.dispose()
})

watch(
  () => props.workspaceId,
  () => {
    if (isScheduledTask.value) invalidateUploads()
    if (!isScheduledTask.value) {
      harness.composerDirty = false
      prompt.value = loadFromCache()
    } else {
      closeComposerQuery()
      mentions.mentionSearchPaths.value = []
      mentions.releaseSubscription()
    }
    void models.loadProviderModels()
  },
)

watch(prompt, (value) => {
  if (isScheduledTask.value) emit('update:prompt', value)
  else saveToCache(value)
  void nextTick(resizeTextarea)
})
watch(
  () => props.prompt,
  (value) => {
    if (isScheduledTask.value && typeof value === 'string' && value !== prompt.value) {
      closeComposerQuery()
      prompt.value = value
    }
  },
)
watch(
  () => props.resetKey,
  () => {
    if (!isScheduledTask.value) return
    invalidateUploads()
    closeComposerQuery()
    mentions.releaseSubscription()
    models.resetSelection()
    selectedSkillIds.value = [...(props.skillIds ?? [])]
  },
)
watch(
  () => props.skillIds,
  (value) => {
    if (
      isScheduledTask.value &&
      JSON.stringify(value ?? []) !== JSON.stringify(selectedSkillIds.value)
    )
      selectedSkillIds.value = [...(value ?? [])]
  },
  { deep: true },
)
watch(selectedSkillIds, (ids) => {
  if (isScheduledTask.value) emit('update:skillIds', [...ids])
})

function handleSend(): void {
  submitDraft()
}

/** "Send later": hand the draft over with its time instead of sending it now. */
function handleSchedule(at: Date): void {
  submitDraft(at)
}

/** Emit the draft (now, or at `at`) and clear the composer for the next one. */
function submitDraft(at?: Date): void {
  if (isScheduledTask.value || !canSend.value) return
  const text = prompt.value.trim()
  const model = localModel.value.trim()
  const skillIds = [...selectedSkillIds.value]
  const effort = localEffort.value.trim()
  if (at) emit('schedule', text, localMode.value, model, skillIds, effort, localHarnessId.value, at)
  else emit('send', text, localMode.value, model, skillIds, effort, localHarnessId.value)
  prompt.value = ''
  selectedSkillIds.value = []
  clearCache()
  closeComposerQuery()
}

function addSkill(id: string): void {
  if (!selectedSkillIds.value.includes(id)) {
    selectedSkillIds.value = [...selectedSkillIds.value, id]
  }
}

function removeSkill(id: string): void {
  selectedSkillIds.value = selectedSkillIds.value.filter((skillId) => skillId !== id)
}

function focusTextarea(): void {
  textareaRef.value?.focus(true)
}

function clearInput(): void {
  prompt.value = ''
  selectedSkillIds.value = []
  if (!isScheduledTask.value) clearCache()
}

/**
 * Prefill the composer without sending (OpenCode fork parity: navigate
 * with prompt). Persists to the per-session cache so it survives remounts.
 * `append` keeps existing text and adds `text` after a blank line (restoring
 * withdrawn or stopped steers or a failed send); `skillIds` reselects skills;
 * `focus` moves the caret to the end.
 */
function setPrompt(
  text: string,
  options: { append?: boolean; focus?: boolean; skillIds?: string[] } = {},
): void {
  // Appending keeps what the user already typed; restored text follows after
  // a blank line.
  const current = prompt.value.replace(/\s+$/, '')
  const next = options.append && current ? `${current}\n\n${text}` : text
  prompt.value = next
  const missingSkillIds = (options.skillIds ?? []).filter(
    (id) => !selectedSkillIds.value.includes(id),
  )
  if (missingSkillIds.length)
    selectedSkillIds.value = [...selectedSkillIds.value, ...missingSkillIds]
  if (!isScheduledTask.value) saveToCache(next)
  void nextTick(resizeTextarea)
  if (options.focus) focusTextarea()
}

let textareaResizeObserver: ResizeObserver | null = null
function resizeTextarea(): void {
  textareaRef.value?.resize()
}
function observeTextareaResize(): void {
  if (typeof ResizeObserver === 'undefined') return
  const el = textareaRef.value?.el
  if (!el) return
  textareaResizeObserver?.disconnect()
  let lastWidth = el.offsetWidth
  textareaResizeObserver = new ResizeObserver((entries) => {
    const width = entries[0]?.contentRect.width ?? 0
    if (width === lastWidth) return
    lastWidth = width
    resizeTextarea()
  })
  textareaResizeObserver.observe(el)
}

/** Function ref that keeps `target` on the rendered element of type `kind`. */
function elementRef<T extends Element>(
  target: Ref<T | null>,
  kind: abstract new () => T,
): (element: Element | ComponentPublicInstance | null) => void {
  return (element) => {
    target.value = element instanceof kind ? element : null
  }
}
const setSuggestionAnchor = elementRef(suggestionAnchor, HTMLElement)
const setFileInput = elementRef(fileInputRef, HTMLInputElement)

defineExpose({ clearInput, chooseMention, setPrompt, uploadChatFiles })

function onComposerKeydown(e: KeyboardEvent): void {
  if (e.key === 'Tab' && e.shiftKey) {
    e.preventDefault()
    toggleMode()
  }
}
</script>
<template>
  <div v-if="stopOnly" class="flex justify-end px-3 pb-2 sm:px-4">
    <ComposerStopButton :can-stop="canStop" :stopping="stopping" @stop="emit('stop')" />
  </div>
  <div
    v-else
    class="relative min-w-0 w-full bg-transparent"
    :class="isScheduledTask ? 'p-0' : ['px-3 pb-2 sm:px-4', attached ? 'pt-0' : 'pt-3 sm:pt-4']"
    @keydown="onComposerKeydown"
  >
    <Popover :open="suggestionOpen" @update:open="onSuggestionOpenChange">
      <PopoverAnchor as-child>
        <div
          :ref="setSuggestionAnchor"
          class="flex flex-col rounded-3xl border bg-card shadow-sm transition-all duration-200 focus-within:border-primary focus-within:shadow-md"
          :class="
            props.uploadDrag?.active ? 'border-primary ring-2 ring-primary/40' : 'border-border'
          "
          data-testid="composer-card"
          @dragover="handleComposerDragOver"
          @drop="handleComposerDrop"
        >
          <div v-if="selectedSkills.length" class="flex flex-wrap gap-1.5 px-4 pt-3">
            <span
              v-for="skill in selectedSkills"
              :key="skill.id"
              :data-testid="`composer-skill-chip-${skill.id}`"
              class="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary"
            >
              <BookText :size="10" />
              {{ skill.name }}
              <button
                type="button"
                class="transition-opacity hover:opacity-70"
                :aria-label="`Remove ${skill.name} skill`"
                :data-testid="`composer-skill-remove-${skill.id}`"
                @click="removeSkill(skill.id)"
              >
                <X :size="11" />
              </button>
            </span>
          </div>
          <button
            v-if="providerMissing"
            type="button"
            data-testid="composer-provider-cta"
            class="mx-4 mt-3 w-fit cursor-pointer rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-xs font-medium text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
            @click="openProviderSettings"
          >
            {{
              localHarnessId === 'native'
                ? 'Connect a provider in Settings'
                : `${harnessLabel} unavailable — check accounts in Provider settings`
            }}
          </button>

          <HarnessMentionImages
            v-if="imageTokens.length"
            :tokens="imageTokens"
            :workspace-id="workspaceId ?? ''"
            removable
            strip-class="px-4 pt-3"
            @remove="removeImageToken"
          />
          <div class="relative">
            <ComposerRichEditor
              ref="textareaRef"
              v-model="prompt"
              :disabled="disabled"
              :placeholder="composerPlaceholder"
              :aria-label="isScheduledTask ? 'Scheduled task prompt' : 'Chat prompt'"
              :aria-invalid="isScheduledTask ? Boolean(promptError) : undefined"
              :aria-describedby="isScheduledTask && promptError ? 'task-prompt-error' : undefined"
              :aria-controls="suggestionOpen ? activeListboxId : undefined"
              :aria-activedescendant="suggestionOpen ? activeOptionId : undefined"
              :test-id="isScheduledTask ? 'task-prompt' : 'composer-textarea'"
              :editor-class="isScheduledTask ? 'min-h-24 md:min-h-24' : ''"
              @keydown="onPromptKeydown"
              @input="mentions.refreshComposerQuery"
            />
            <div
              v-if="!isScheduledTask && mentionPopupCandidates.length > 0"
              class="absolute bottom-full left-4 right-4 z-10 mb-1 rounded-lg border border-border bg-popover shadow-md"
            >
              <HarnessMentionSheet
                :label="composerKind === 'skill' ? 'Skill suggestions' : 'Mention suggestions'"
                :candidates="mentionPopupCandidates"
                :active-index="mentionIndex"
                @select="requestMentionSelect"
                @hover="mentionIndex = $event"
              />
            </div>
            <p
              v-if="isScheduledTask && promptError"
              id="task-prompt-error"
              class="border-t border-destructive/20 bg-destructive/5 px-4 py-2 text-xs text-destructive"
              data-testid="task-prompt-error"
              role="alert"
            >
              {{ promptError }}
            </p>
          </div>

          <div
            class="flex flex-wrap items-center gap-1 p-2 pl-2 pb-2"
            data-testid="composer-toolbar"
          >
            <div
              v-show="!voiceBusy"
              class="flex min-w-0 flex-[1_1_10rem] flex-wrap items-center gap-1"
              data-testid="composer-toolbar-leading"
            >
              <ComposerModeMenu
                :engines="engines"
                :harness-id="localHarnessId"
                :mode="localMode"
                :engine-locked="engineLocked"
                :disabled="pickersLocked"
                :engine-unavailable="engineUnavailable"
                @select="setHarnessMode"
                @open-settings="openProviderSettings"
              />

              <ModelPicker
                :model="localModel"
                :effort="localEffort"
                :models="catalog"
                :recent="{
                  models: recentModels,
                  efforts: localHarnessId !== 'claude' ? recentEntries : [],
                }"
                :loading="modelLoading"
                :disabled="pickersLocked"
                :default-option="isScheduledTask ? 'Agent default' : undefined"
                @update:model="setModel"
                @update:effort="setEffort"
              />
            </div>

            <div
              class="flex items-center gap-1"
              :class="voiceBusy ? 'min-w-0 flex-1' : 'ml-auto shrink-0'"
            >
              <ComposerContextRing
                v-if="!isScheduledTask && !voiceBusy"
                :percent="contextPercent"
                :known="contextLimit > 0"
                :open="contextOpen"
                @toggle="emit('toggle-context')"
              />
              <div v-if="workspaceId" v-show="!voiceBusy" class="relative">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  class="h-8 w-8 text-muted-foreground hover:text-foreground"
                  :disabled="!canManageFiles || isUploading"
                  title="Upload a file to the workspace"
                  aria-label="Upload a file to the workspace"
                  data-testid="composer-attach"
                  @click="triggerFileUpload"
                >
                  <Loader2 v-if="isUploading" :size="16" class="animate-spin" />
                  <Paperclip v-else :size="16" />
                </Button>
                <input
                  :ref="setFileInput"
                  type="file"
                  multiple
                  class="hidden"
                  data-testid="composer-file-input"
                  @change="handleFileInput"
                />
              </div>
              <VoiceInputControl
                v-if="workspaceId && !isScheduledTask"
                :workspace-id="workspaceId"
                :context-key="`${sessionId ?? ''}:${resetKey ?? ''}:${localHarnessId}`"
                :disabled="disabled || sending"
                @result="insertDictation"
                @busy="voiceBusy = $event"
              />
              <ComposerStopButton
                v-if="steering && hasText && !voiceBusy"
                ghost
                :can-stop="canStop"
                :stopping="stopping"
                @stop="emit('stop')"
              />
              <template v-if="!isScheduledTask && !voiceBusy">
                <ComposerStopButton
                  v-if="primaryIsStop"
                  :can-stop="canStop"
                  :stopping="stopping"
                  @stop="emit('stop')"
                />
                <ComposerSendButton
                  v-else
                  :can-send="canSend"
                  :title="sendTitle"
                  @send="handleSend()"
                  @schedule="handleSchedule"
                />
              </template>
            </div>
          </div>
        </div>
      </PopoverAnchor>
      <PopoverContent
        v-if="suggestionOpen"
        side="top"
        align="start"
        :side-offset="6"
        :avoid-collisions="false"
        :disable-autofocus="true"
        :disable-outside-pointer-events="false"
        :style="{ maxHeight: `${suggestionMaxHeight}px` }"
        class="z-[100] min-h-0 w-[var(--reka-popover-trigger-width)] max-w-[calc(100vw-2rem)] overflow-y-auto rounded-xl border border-border bg-card p-0 shadow-lg"
        data-testid="composer-suggestions-portal"
        @placed="clampSuggestionIntoViewport"
        @open-auto-focus.prevent
        @close-auto-focus.prevent
        @escape-key-down.prevent="closeComposerQuery"
      >
        <HarnessMentionSheet
          :label="composerKind === 'skill' ? 'Skill suggestions' : 'Mention suggestions'"
          :listbox-id="activeListboxId"
          :candidates="mentionCandidates"
          :active-index="mentionIndex"
          @select="requestMentionSelect"
          @hover="mentionIndex = $event"
        />
      </PopoverContent>
    </Popover>
    <p v-if="busyMessage" class="mt-2 text-center text-xs text-amber-600 dark:text-amber-400">
      {{ busyMessage }}
    </p>
  </div>
</template>
