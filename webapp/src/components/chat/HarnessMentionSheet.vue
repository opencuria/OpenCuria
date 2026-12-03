<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { createPointerHoverGate, type MentionCandidate } from '@opencuria/chat-core/harnessMentions'
import WorkspaceFileIcon from '@/components/files/WorkspaceFileIcon.vue'

const props = withDefaults(
  defineProps<{
    candidates: MentionCandidate[]
    activeIndex: number
    listboxId?: string
    label?: string
  }>(),
  { label: 'Mention suggestions' },
)

const listboxId = props.listboxId ?? 'composer-mention-options'

const emit = defineEmits<{
  select: [candidate: MentionCandidate]
  hover: [index: number]
}>()

const listRef = ref<HTMLElement | null>(null)
const pointerHover = createPointerHoverGate()

function onOptionMouseMove(event: MouseEvent, index: number): void {
  if (!pointerHover.moved(event)) return
  emit('hover', index)
}

function scrollActiveIntoView(): void {
  const active = listRef.value?.querySelector<HTMLElement>(
    `[data-mention-index="${String(props.activeIndex)}"]`,
  )
  if (typeof active?.scrollIntoView === 'function') {
    active.scrollIntoView({ block: 'nearest' })
  }
}

watch(
  () => [props.activeIndex, props.candidates.length] as const,
  () => {
    void nextTick(scrollActiveIntoView)
  },
)
</script>

<template>
  <div
    :id="listboxId"
    class="px-2 pb-2 pt-1"
    role="listbox"
    :aria-label="label"
    data-testid="composer-mention-sheet"
  >
    <div ref="listRef" class="max-h-48 overflow-y-auto py-1">
      <button
        v-for="(candidate, idx) in candidates"
        :id="`${listboxId}-option-${idx}`"
        :key="`${candidate.kind}:${candidate.insert}`"
        type="button"
        role="option"
        :aria-selected="idx === activeIndex"
        :data-mention-index="idx"
        class="flex w-full items-center gap-2 rounded-md px-3 py-1.5 text-left text-xs transition-colors"
        :class="
          idx === activeIndex
            ? 'bg-muted text-foreground'
            : 'text-muted-foreground hover:text-foreground'
        "
        :data-testid="
          label === 'Skill suggestions' ? 'composer-skill-option' : 'composer-mention-option'
        "
        @mousedown.prevent="emit('select', candidate)"
        @mousemove="onOptionMouseMove($event, idx)"
      >
        <WorkspaceFileIcon
          v-if="candidate.kind === 'file'"
          :path="
            candidate.insert.startsWith('file:')
              ? candidate.insert.slice('file:'.length)
              : candidate.insert
          "
          :size="15"
        />
        <span
          v-else
          class="rounded px-1 py-0.5 text-[10px] font-medium"
          :class="
            candidate.kind === 'agent' || candidate.kind === 'skill'
              ? 'bg-primary/10 text-primary'
              : 'bg-muted text-muted-foreground'
          "
        >
          {{ candidate.kind }}
        </span>
        <span class="min-w-0 flex-1 truncate">{{ candidate.label }}</span>
        <span
          v-if="candidate.detail"
          class="max-w-[40%] shrink-0 truncate text-xs text-muted-foreground"
          >{{ candidate.detail }}</span
        >
      </button>
    </div>
  </div>
</template>
