<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { toReactive } from '@vueuse/core'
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
import { resolveCatalogModel } from '@opencuria/chat-core/harnessModels'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import { useChatInputCache } from '@/composables/useChatInputCache'
import { useComposerAvailability } from '@/composables/composer/useComposerAvailability'
import type { ComposerRunState } from '@/composables/composer/useComposerAvailability'
import { useComposerContext } from '@/composables/composer/useComposerContext'
import { useComposerMentions } from '@/composables/composer/useComposerMentions'
import type { ComposerMentionProps } from '@/composables/composer/useComposerMentions'
import { openProviderSettings, useComposerModels } from '@/composables/composer/useComposerModels'
import type { ComposerSelectionProps } from '@/composables/composer/useComposerModels'
import { useComposerSkills } from '@/composables/composer/useComposerSkills'
import { useComposerTaskSync } from '@/composables/composer/useComposerTaskSync'
import type { ComposerTask } from '@/composables/composer/useComposerTaskSync'
import { useComposerTextareaResize } from '@/composables/composer/useComposerTextareaResize'
import { useComposerUploads } from '@/composables/composer/useComposerUploads'
import ModelPicker from '@/components/common/ModelPicker.vue'
import { elementRef } from '@/components/elementRef'
import type { ComposerDraft } from './composerDraft'
import type {
  ChatUploadDragState,
  ComposerContextUsage,
  ComposerEditor,
  ComposerMentionControl,
  ComposerSelection,
  ComposerSession,
} from './composerProps'
import { useHarnessStore } from '@/stores/harness'

const props = defineProps<{
  session?: ComposerSession | undefined
  selection?: ComposerSelection | undefined
  run?: ComposerRunState | undefined
  files?: FileNode[] | undefined
  skillOptions?: SelectableSkill[] | undefined
  mentionControl?: ComposerMentionControl | undefined
  /**
   * True when a composer sheet is rendered directly above the input. Removes
   * the wrapper top padding so the sheet sits flush on the input card.
   */
  attached?: boolean | undefined
  context?: ComposerContextUsage | undefined
  uploadDrag?: ChatUploadDragState | undefined
  /** Scheduled-task editor: the shared composer without chat-only state. */
  task?: ComposerTask | undefined
}>()

const emit = defineEmits<{
  send: [draft: ComposerDraft]
  /** "Send later": the same draft as `send`, delivered at `at`. */
  schedule: [draft: ComposerDraft, at: Date]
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

const isScheduledTask = computed(() => props.task !== undefined)
const workspaceId = computed(() => props.session?.workspaceId)
/** Run state with every flag spelled out (absent means false). */
const run = computed(() => {
  const state: ComposerRunState = props.run ?? {}
  return {
    disabled: state.disabled ?? false,
    sending: state.sending ?? false,
    stoppable: state.stoppable ?? false,
    stopping: state.stopping ?? false,
    busyMessage: state.busyMessage ?? '',
  }
})
const prompt = ref(props.task?.prompt ?? '')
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
const textareaRef = ref<ComposerEditor | null>(null)
const textareaSize = useComposerTextareaResize(textareaRef)
const resizeTextarea = textareaSize.resize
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
const { selectedSkillIds, selectedSkills, addSkill, addSkills, removeSkill } = useComposerSkills(
  () => props.skillOptions,
  props.task?.skillIds ?? [],
)

const { loadFromCache, saveToCache, clearCache } = useChatInputCache(
  () => workspaceId.value ?? '',
  () => props.session?.sessionId,
  () => localHarnessId.value,
)

/** The grouped props in the flat shape the composer composables read. */
const selectionProps = toReactive(
  computed<ComposerSelectionProps>(() => ({ ...props.session, ...props.selection })),
)
const mentionProps = toReactive(
  computed<ComposerMentionProps>(() => ({
    workspaceId: workspaceId.value,
    files: props.files,
    skillOptions: props.skillOptions,
    mentionControlled: props.mentionControl !== undefined,
    mentionActiveIndex: props.mentionControl?.activeIndex,
    filesAvailable: props.task?.filesAvailable,
  })),
)

const models = useComposerModels(
  selectionProps,
  isScheduledTask,
  { prompt, load: loadFromCache, save: saveToCache, clear: clearCache },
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
  offersAgentDefault,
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

const hasText = computed(() => prompt.value.trim().length > 0)
const { canSend, canStop, steering, primaryIsStop, sendTitle, pickersLocked, placeholder } =
  useComposerAvailability({
    run: () => run.value,
    isScheduledTask,
    hasText,
    voiceBusy,
    sessionId: () => props.session?.sessionId,
    harnessId: localHarnessId,
    model: localModel,
  })
const canManageFiles = computed(
  () =>
    !run.value.disabled &&
    !run.value.sending &&
    Boolean(workspaceId.value) &&
    (props.task?.filesAvailable ?? true),
)

const mentions = useComposerMentions(mentionProps, {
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
  workspaceId: () => workspaceId.value,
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
const { fileInputRef, isUploading, invalidateUploads, uploadChatFiles } = uploads

const { contextLimit, contextPercent, metrics } = useComposerContext({
  used: () => props.context?.used,
  limit: () => props.context?.limit,
  fallbackLimit: () =>
    resolveCatalogModel(catalog.value, localModel.value)?.context_length ??
    (localHarnessId.value === 'claude' ? 200_000 : 0),
})
watch(
  metrics,
  (value) => {
    emit('context-metrics', value)
  },
  { immediate: true },
)

onMounted(() => {
  if (!isScheduledTask.value) {
    const cached = loadFromCache()
    if (cached) prompt.value = cached
  }
  models.start()
  void nextTick(() => {
    resizeTextarea()
    textareaSize.observe()
  })
})

onBeforeUnmount(() => {
  models.dispose()
  uploads.dispose()
  if (!isScheduledTask.value) saveToCache(prompt.value)
  textareaSize.dispose()
  mentions.dispose()
})

watch(workspaceId, () => {
  if (isScheduledTask.value) {
    invalidateUploads()
    closeComposerQuery()
    mentions.mentionSearchPaths.value = []
    mentions.releaseSubscription()
  } else {
    harness.composerDirty = false
    prompt.value = loadFromCache()
  }
  void models.loadProviderModels()
})

watch(prompt, (value) => {
  if (isScheduledTask.value) emit('update:prompt', value)
  else saveToCache(value)
  void nextTick(resizeTextarea)
})
useComposerTaskSync({
  task: () => props.task,
  prompt,
  skillIds: selectedSkillIds,
  reset: () => {
    invalidateUploads()
    closeComposerQuery()
    mentions.releaseSubscription()
    models.resetSelection()
  },
  closeQuery: closeComposerQuery,
  emitSkillIds: (ids) => {
    emit('update:skillIds', ids)
  },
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
  const draft: ComposerDraft = {
    prompt: prompt.value.trim(),
    mode: localMode.value,
    model: localModel.value.trim(),
    skillIds: [...selectedSkillIds.value],
    effort: localEffort.value.trim(),
    harnessId: localHarnessId.value,
  }
  if (at) emit('schedule', draft, at)
  else emit('send', draft)
  prompt.value = ''
  selectedSkillIds.value = []
  clearCache()
  closeComposerQuery()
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
  addSkills(options.skillIds ?? [])
  if (!isScheduledTask.value) saveToCache(next)
  void nextTick(resizeTextarea)
  if (options.focus) focusTextarea()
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
  <div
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
          @dragover="uploads.handleComposerDragOver"
          @drop="uploads.handleComposerDrop"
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
              :disabled="run.disabled"
              :placeholder="placeholder"
              :aria-label="isScheduledTask ? 'Scheduled task prompt' : 'Chat prompt'"
              :aria-invalid="task ? Boolean(task.promptError) : undefined"
              :aria-describedby="task?.promptError ? 'task-prompt-error' : undefined"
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
              v-if="task?.promptError"
              id="task-prompt-error"
              class="border-t border-destructive/20 bg-destructive/5 px-4 py-2 text-xs text-destructive"
              data-testid="task-prompt-error"
              role="alert"
            >
              {{ task.promptError }}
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
                :engine-locked="session?.engineLocked ?? false"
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
                :default-option="offersAgentDefault ? 'Agent default' : undefined"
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
                :open="context?.open ?? false"
                @toggle="emit('toggle-context')"
              />
              <Button
                v-if="workspaceId"
                v-show="!voiceBusy"
                type="button"
                variant="ghost"
                size="icon"
                class="h-8 w-8 text-muted-foreground hover:text-foreground"
                :disabled="!canManageFiles || isUploading"
                title="Upload a file to the workspace"
                aria-label="Upload a file to the workspace"
                data-testid="composer-attach"
                @click="uploads.triggerFileUpload"
              >
                <Loader2 v-if="isUploading" :size="16" class="animate-spin" />
                <Paperclip v-else :size="16" />
              </Button>
              <input
                v-if="workspaceId"
                :ref="setFileInput"
                type="file"
                multiple
                class="hidden"
                data-testid="composer-file-input"
                @change="uploads.handleFileInput"
              />
              <VoiceInputControl
                v-if="workspaceId && !isScheduledTask"
                :workspace-id="workspaceId"
                :context-key="`${session?.sessionId ?? ''}:${task?.resetKey ?? ''}:${localHarnessId}`"
                :disabled="run.disabled || run.sending"
                @result="insertDictation"
                @busy="voiceBusy = $event"
              />
              <ComposerStopButton
                v-if="steering && hasText && !voiceBusy"
                ghost
                :can-stop="canStop"
                :stopping="run.stopping"
                @stop="emit('stop')"
              />
              <template v-if="!isScheduledTask && !voiceBusy">
                <ComposerStopButton
                  v-if="primaryIsStop"
                  :can-stop="canStop"
                  :stopping="run.stopping"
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
    <p v-if="run.busyMessage" class="mt-2 text-center text-xs text-amber-600 dark:text-amber-400">
      {{ run.busyMessage }}
    </p>
  </div>
</template>
