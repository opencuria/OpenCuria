<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from '@lucide/vue'
import OpenCuriaLogo from '@/components/branding/OpenCuriaLogo.vue'
import type { HarnessPart } from '@opencuria/chat-core/harness'
import { useHarnessStore } from '@/stores/harness'
import {
  formatSubagentType,
  subtaskActivityLabel,
  resolveChildSessionId,
} from '@opencuria/chat-core/harnessSubtaskActivity'
import { formatHarnessModelEffort, type ProviderModel } from '@opencuria/chat-core/harnessModels'
import { useModelCatalog } from '@/composables/useModelCatalog'
import HarnessDesktopMini from './HarnessDesktopMini.vue'

const props = defineProps<{
  part: HarnessPart
  models?: ProviderModel[] | undefined
}>()

const emit = defineEmits<{
  openSubtask: [childSessionId: string]
}>()

const harness = useHarnessStore()

const childId = computed(() => resolveChildSessionId(props.part))

const modelCatalog = useModelCatalog(() => props.models)

const agentLabel = computed(() => {
  const raw = props.part.meta?.['agent'] ?? props.part.display?.agent
  return formatSubagentType(typeof raw === 'string' ? raw : null)
})

const childMessages = computed(() => {
  if (!childId.value) return []
  return harness.messagesBySession[childId.value] ?? []
})

const childSession = computed(() => {
  if (!childId.value) return null
  return harness.sessions.find((session) => session.id === childId.value) ?? null
})

function metaString(key: string): string {
  const raw = props.part.meta?.[key] ?? props.part.display?.[key]
  return typeof raw === 'string' ? raw.trim() : ''
}

/** The first value that is not blank, trimmed. */
function firstFilled(...values: (string | null | undefined)[]): string {
  for (const value of values) {
    const trimmed = (value ?? '').trim()
    if (trimmed) return trimmed
  }
  return ''
}

const modelLabel = computed(() => {
  const lastAssistant = [...childMessages.value]
    .reverse()
    .find((message) => message.role === 'assistant')
  const session = childSession.value
  const modelId = firstFilled(metaString('model'), session?.model, lastAssistant?.model)
  const effort = firstFilled(
    metaString('reasoning_effort'),
    session?.reasoning_effort,
    lastAssistant?.reasoning_effort,
  )
  if (!modelId && !effort) return null
  return formatHarnessModelEffort(modelId, effort, modelCatalog.value)
})

const activity = computed(() => subtaskActivityLabel(props.part, childMessages.value))

const isRunning = computed(() => props.part.state === 'running')

const showDesktopMini = computed(() => {
  const agent = props.part.meta?.['agent']
  return typeof agent === 'string' && agent.toLowerCase() === 'computeruse' && isRunning.value
})

function handleOpen(): void {
  if (childId.value) emit('openSubtask', childId.value)
}
</script>

<template>
  <button
    type="button"
    data-testid="harness-subtask-row"
    class="flex w-full min-w-0 items-start gap-2 rounded-md px-2 py-1.5 text-left transition-colors disabled:cursor-default"
    :class="childId ? 'cursor-pointer hover:bg-muted/60' : ''"
    :disabled="!childId"
    @click="handleOpen"
  >
    <span
      data-testid="harness-subtask-indicator"
      :data-running="isRunning ? '1' : '0'"
      class="mt-0.5 flex size-[18px] shrink-0 items-center justify-center"
    >
      <OpenCuriaLogo
        v-if="isRunning"
        icon-only
        motion="working"
        alt=""
        class="size-[18px] motion-reduce:hidden"
      />
      <span
        class="h-1.5 w-1.5 rounded-full bg-muted-foreground"
        :class="isRunning ? 'hidden motion-reduce:inline-block' : ''"
      />
    </span>
    <span class="min-w-0 flex-1">
      <span class="flex min-w-0 items-baseline gap-1.5">
        <span
          data-testid="harness-subtask-title"
          class="truncate text-sm font-medium"
          :class="isRunning ? 'harness-shimmer' : 'text-foreground'"
        >
          {{ part.title || 'Subagent task' }}
        </span>
        <span
          v-if="agentLabel"
          data-testid="harness-subtask-type"
          class="shrink-0 text-xs font-normal text-muted-foreground"
        >
          {{ agentLabel }}
        </span>
        <span
          v-if="modelLabel"
          data-testid="harness-subtask-model"
          class="shrink-0 text-xs font-normal text-muted-foreground"
        >
          {{ modelLabel }}
        </span>
        <ChevronRight v-if="childId" :size="14" class="ml-auto shrink-0 text-muted-foreground" />
      </span>
      <span
        v-if="activity"
        data-testid="harness-subtask-activity"
        class="mt-0.5 block truncate text-xs text-muted-foreground"
      >
        {{ activity }}
      </span>
      <HarnessDesktopMini v-if="showDesktopMini" />
    </span>
  </button>
</template>
