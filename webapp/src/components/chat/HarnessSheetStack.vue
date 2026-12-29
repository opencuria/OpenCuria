<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import HarnessContextSheet from '@/components/chat/HarnessContextSheet.vue'
import HarnessMentionSheet from '@/components/chat/HarnessMentionSheet.vue'
import HarnessNoticeSheet from '@/components/chat/HarnessNoticeSheet.vue'
import HarnessPermissionSheet from '@/components/chat/HarnessPermissionSheet.vue'
import HarnessProcessSheet from '@/components/chat/HarnessProcessSheet.vue'
import HarnessQueueSheet from '@/components/chat/HarnessQueueSheet.vue'
import HarnessQuestionSheet from '@/components/chat/HarnessQuestionSheet.vue'
import HarnessTodoSheet from '@/components/chat/HarnessTodoSheet.vue'
import type { MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import type { ComposerSheet } from '@opencuria/chat-core/composerSheets'
import type { HarnessPermissionResponse } from '@opencuria/chat-core/harness'

const props = defineProps<{
  sheets: ComposerSheet[]
  questionSubmitting?: boolean
  permissionResolving?: boolean
  /** Scheduled messages cannot be sent now (the chat takes no messages). */
  scheduledSendDisabled?: boolean
}>()

const emit = defineEmits<{
  'mention-select': [candidate: MentionCandidate]
  'mention-hover': [index: number]
  'question-submit': [requestId: string, answers: string[]]
  'question-skip': [requestId: string]
  resolve: [requestId: string, response: HarnessPermissionResponse]
  'close-context': []
  'close-processes': []
  'dismiss-notice': [messageId: string]
  'withdraw-steer': [steerId: string]
  'send-scheduled': [messageId: string]
  'withdraw-scheduled': [messageId: string]
  'reschedule-scheduled': [messageId: string, at: Date]
}>()

const todoOpen = ref(false)
/** The topmost sheet: the only interactive one. */
const topSheet = computed(() => props.sheets[0])

watch(
  () => props.sheets,
  (sheets) => {
    if (sheets.some((sheet) => sheet.kind === 'todos')) return
    todoOpen.value = false
  },
)

function peekOffset(index: number): number {
  return (index + 1) * 10
}
</script>

<template>
  <div
    v-if="sheets.length > 0"
    class="-mb-px mx-6 shrink-0 sm:mx-7"
    data-testid="composer-sheet-stack"
  >
    <div class="relative">
      <!-- Peek edges of the lower sheets (iOS sheet-stack style). -->
      <div
        v-for="(sheet, index) in sheets.slice(1)"
        :key="`${sheet.kind}-${index}`"
        aria-hidden="true"
        data-testid="composer-sheet-peek"
        class="pointer-events-none absolute inset-x-3 rounded-t-xl border border-b-0 border-border bg-card"
        :style="{ top: `-${peekOffset(index)}px`, height: `${peekOffset(index) + 10}px` }"
      />
      <!-- Topmost sheet: the only interactive one. -->
      <div
        class="relative rounded-t-xl border border-b-0 border-border bg-card shadow-lg"
        data-testid="composer-sheet-top"
        :data-sheet-kind="topSheet?.kind"
      >
        <template v-if="topSheet?.kind === 'mention' && topSheet?.mention">
          <HarnessMentionSheet
            :candidates="topSheet.mention.candidates"
            :active-index="topSheet.mention.activeIndex"
            @select="emit('mention-select', $event)"
            @hover="emit('mention-hover', $event)"
          />
        </template>
        <template v-else-if="topSheet?.kind === 'processes'">
          <HarnessProcessSheet @close="emit('close-processes')" />
        </template>
        <template v-else-if="topSheet?.kind === 'question' && topSheet?.questions">
          <HarnessQuestionSheet
            :requests="topSheet.questions"
            :submitting="questionSubmitting"
            @submit="(requestId, answers) => emit('question-submit', requestId, answers)"
            @skip="(requestId) => emit('question-skip', requestId)"
          />
        </template>
        <template v-else-if="topSheet?.kind === 'permission' && topSheet?.permissions">
          <HarnessPermissionSheet
            :requests="topSheet.permissions"
            :resolving="permissionResolving"
            @resolve="(requestId, response) => emit('resolve', requestId, response)"
          />
        </template>
        <template v-else-if="topSheet?.kind === 'queue'">
          <HarnessQueueSheet
            :steers="topSheet.queue ?? []"
            :sending="topSheet.sending ?? []"
            :scheduled="topSheet.scheduled ?? []"
            :send-disabled="scheduledSendDisabled"
            @withdraw="(steerId) => emit('withdraw-steer', steerId)"
            @send-scheduled="(messageId) => emit('send-scheduled', messageId)"
            @withdraw-scheduled="(messageId) => emit('withdraw-scheduled', messageId)"
            @reschedule-scheduled="(messageId, at) => emit('reschedule-scheduled', messageId, at)"
          />
        </template>
        <template v-else-if="topSheet?.kind === 'notice' && topSheet?.notice">
          <HarnessNoticeSheet
            :notice="topSheet.notice"
            @dismiss="(messageId) => emit('dismiss-notice', messageId)"
          />
        </template>
        <template v-else-if="topSheet?.kind === 'context' && topSheet?.context">
          <HarnessContextSheet :context="topSheet.context" @close="emit('close-context')" />
        </template>
        <template v-else-if="topSheet?.kind === 'todos' && topSheet?.todos">
          <HarnessTodoSheet v-model:open="todoOpen" :todos="topSheet.todos" />
        </template>
      </div>
    </div>
  </div>
</template>
