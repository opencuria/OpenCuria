<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { Skeleton } from '@/components/ui/skeleton'
import { Button } from '@/components/ui/button'
import EmptyState from '@/components/common/EmptyState.vue'
import { CloudAlert, Loader2, MessageSquare } from '@lucide/vue'
import type { HarnessMessage } from '@opencuria/chat-core/harness'
import { isOptimisticPrompt, sortHarnessMessages } from '@opencuria/chat-core/harnessSnapshots'
import { messageRenderKey } from '@opencuria/chat-core/optimisticPrompts'
import { useVirtualRows } from '@/composables/useVirtualRows'
import { pinHarnessMessageKey } from '@/lib/harnessMessagePin'
import HarnessMessageView from './HarnessMessageView.vue'
import type { HarnessMessageDisplay, HarnessMessageEvents } from './harnessMessageProps'

const props = defineProps<
  HarnessMessageDisplay & {
    messages: HarnessMessage[]
    loading?: boolean
    /** Why there are no messages to show. */
    loadError?: string | null
    streamingMessageId?: string | null
    /** Adds a page of older messages in front; null when all are shown. */
    loadOlder?: () => Promise<void> | null
  }
>()

const emit = defineEmits<HarnessMessageEvents & { reload: [] }>()

type RenderEntry =
  | { kind: 'message'; message: HarnessMessage }
  | { kind: 'spacer'; id: string; height: number }

interface HeightChange {
  node: HTMLElement
  id: string
  height: number
  prior: number
}

/** Shorter transcripts render every row. */
const VIRTUAL_FROM = 20
/** Older messages are requested this many viewports before the first one. */
const LOAD_AHEAD_VIEWPORTS = 2

const scrollEl = ref<HTMLElement | null>(null)
const loadingOlder = ref(false)
const stickToBottom = ref(true)
const observer = ref<ResizeObserver | null>(null)
const observedNodes = new Set<HTMLElement>()
const scrollAnchor = ref<{ id: string; top: number } | null>(null)
let resizeFrame = 0
let lastScrollTop = 0
const sortedMessages = computed(() => sortHarnessMessages(props.messages))
const virtualEnabled = computed(() => sortedMessages.value.length >= VIRTUAL_FROM)
// Rows are identified by render key: a sent prompt keeps its row (height,
// pin, scroll anchor) when the server's copy replaces the optimistic one.
const rows = useVirtualRows({ estimate: 120, gap: 24 })

/** The render key of a message row element. */
function messageIdOf(node: HTMLElement): string | undefined {
  return node.dataset['messageId']
}

function messageNodes(el: HTMLElement): HTMLElement[] {
  return [...el.querySelectorAll<HTMLElement>('[data-message-id]')]
}

function syncMessageIndex(messages: HarnessMessage[]): void {
  if (rows.sync(messages.map(messageRenderKey)) && scrollEl.value) scheduleRangeUpdate()
}

syncMessageIndex(sortedMessages.value)

// Measurement changes update spacer heights without rebuilding the message
// index; scrolling only touches the bounded visible/pinned index set.
const renderEntries = computed<RenderEntry[]>(() => {
  const messages = sortedMessages.value
  if (!virtualEnabled.value) return messages.map((message) => ({ kind: 'message', message }))
  return rows.segments().flatMap((segment): RenderEntry[] => {
    if (segment.kind === 'gap') return [{ kind: 'spacer', id: segment.id, height: segment.height }]
    const message = messages[segment.index]
    return message ? [{ kind: 'message', message }] : []
  })
})

/** The summary belongs to the final answer of the session, nowhere else. */
const lastMessageId = computed(() => {
  const last = sortedMessages.value[sortedMessages.value.length - 1]
  return last?.role === 'assistant' ? last.id : null
})

const resolvedStreamingId = computed(() => {
  const match = sortedMessages.value.find((message) => message.id === props.streamingMessageId)
  return match?.role === 'assistant' && match.completed_at == null ? match.id : null
})

function isNearBottom(el: HTMLElement): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight < 80
}
function firstVisibleMessage(el: HTMLElement): HTMLElement | undefined {
  const viewport = el.getBoundingClientRect()
  return messageNodes(el).find((node) => {
    const rect = node.getBoundingClientRect()
    return rect.bottom > viewport.top && rect.top < viewport.bottom
  })
}
function onScroll(): void {
  const el = scrollEl.value
  if (!el) return
  // Only scrolling up lets go of the tail: a live answer may have grown
  // between showing its end and this event.
  const scrolledUp = el.scrollTop < lastScrollTop
  lastScrollTop = el.scrollTop
  stickToBottom.value = isNearBottom(el) || (stickToBottom.value && !scrolledUp)
  const first = firstVisibleMessage(el)
  const id = first ? messageIdOf(first) : undefined
  scrollAnchor.value = first && id ? { id, top: first.getBoundingClientRect().top } : null
  scheduleRangeUpdate()
  void loadOlderNearStart()
}
function showEnd(el: HTMLElement): void {
  el.scrollTop = el.scrollHeight
  lastScrollTop = el.scrollTop
}
async function scrollToBottom(force = false): Promise<void> {
  await nextTick()
  const el = scrollEl.value
  if (el && (force || stickToBottom.value)) showEnd(el)
}

function updateRange(): void {
  const el = scrollEl.value
  if (!el || !virtualEnabled.value) {
    rows.setRange({ start: 0, end: sortedMessages.value.length })
    return
  }
  rows.setRange(rows.rangeFor(el.scrollTop, el.scrollTop + el.clientHeight))
}
function scheduleRangeUpdate(): void {
  if (!virtualEnabled.value || resizeFrame) return
  resizeFrame = requestAnimationFrame(() => {
    resizeFrame = 0
    updateRange()
  })
}

function syncObservedMessages(): void {
  const resizeObserver = observer.value
  const el = scrollEl.value
  if (!resizeObserver || !el) return

  const currentNodes = new Set(messageNodes(el))
  for (const node of observedNodes) {
    if (!currentNodes.has(node)) {
      resizeObserver.unobserve(node)
      observedNodes.delete(node)
    }
  }
  for (const node of currentNodes) {
    if (!observedNodes.has(node)) {
      resizeObserver.observe(node)
      observedNodes.add(node)
    }
  }
}

/** Rows of `el` whose measured height differs from the known one. */
function heightChanges(entries: ResizeObserverEntry[], el: HTMLElement): HeightChange[] {
  const changes: HeightChange[] = []
  for (const entry of entries) {
    const node = entry.target
    if (!(node instanceof HTMLElement)) continue
    const id = messageIdOf(node)
    if (!id || !rows.hasRow(id) || !el.contains(node)) continue
    const height = entry.contentRect.height
    const prior = rows.knownHeight(id)
    if (height !== prior) changes.push({ node, id, height, prior })
  }
  return changes
}

/** Keep `anchorNode` at its place on screen after the heights above it changed. */
function keepAnchorInPlace(el: HTMLElement, anchorNode: HTMLElement): void {
  const anchorId = messageIdOf(anchorNode) ?? ''
  const savedAnchor = scrollAnchor.value
  const priorTop =
    savedAnchor?.id === anchorId ? savedAnchor.top : anchorNode.getBoundingClientRect().top
  void nextTick(() => {
    const current = messageNodes(el).find((node) => messageIdOf(node) === anchorId)
    if (!current) return
    const delta = current.getBoundingClientRect().top - priorTop
    if (Math.abs(delta) > 0.5) el.scrollTop += delta
    scrollAnchor.value = { id: anchorId, top: current.getBoundingClientRect().top }
  })
}

/** The saved scroll anchor's row, else the first row reaching into the viewport. */
function anchorRow(el: HTMLElement): HTMLElement | undefined {
  const saved = scrollAnchor.value
  if (saved) return messageNodes(el).find((node) => messageIdOf(node) === saved.id)
  const top = el.getBoundingClientRect().top
  return messageNodes(el).find((node) => node.getBoundingClientRect().bottom > top)
}

/** Height that `changes` add above the anchor row (negative when rows shrank). */
function heightDeltaAbove(changes: HeightChange[], anchorNode: HTMLElement | undefined): number {
  const anchorTop = scrollAnchor.value?.top ?? anchorNode?.getBoundingClientRect().top ?? 0
  let delta = 0
  for (const { node, height, prior } of changes) {
    if (node !== anchorNode && node.getBoundingClientRect().top < anchorTop) delta += height - prior
  }
  return delta
}

function onResize(entries: ResizeObserverEntry[]): void {
  const el = scrollEl.value
  if (!el) return
  const changes = heightChanges(entries, el)
  // ResizeObserver may report already-settled boxes after observing or a
  // rerender. Do not schedule more work for those no-op notifications.
  if (changes.length === 0) return

  const anchorNode = anchorRow(el)
  const heightDeltaAboveAnchor = heightDeltaAbove(changes, anchorNode)
  rows.setHeights(new Map(changes.map(({ id, height }) => [id, height])))

  // Also what follows a streaming answer: its row grows, never per delta.
  if (stickToBottom.value) {
    void nextTick(() => {
      if (stickToBottom.value) showEnd(el)
      scheduleRangeUpdate()
    })
    return
  }
  if (anchorNode) {
    keepAnchorInPlace(el, anchorNode)
  } else if (heightDeltaAboveAnchor !== 0) {
    void nextTick(() => {
      el.scrollTop += heightDeltaAboveAnchor
    })
  }
  scheduleRangeUpdate()
}

function isNearStart(): boolean {
  const el = scrollEl.value
  return !!el && el.scrollTop <= el.clientHeight * LOAD_AHEAD_VIEWPORTS
}

/** Load pages of older messages until enough of them are above the viewport. */
async function loadOlderNearStart(): Promise<void> {
  if (loadingOlder.value) return
  let shown = 0
  while (sortedMessages.value.length > shown && isNearStart()) {
    const page = props.loadOlder?.()
    if (!page) break
    shown = sortedMessages.value.length
    loadingOlder.value = true
    await page
    await nextTick()
  }
  loadingOlder.value = false
}

/** Messages added in front must not move what the reader is looking at. */
function keepPlaceOnPrepend(messages: HarnessMessage[], previous: HarnessMessage[]): void {
  const el = scrollEl.value
  const [first] = previous
  if (!el || !first || stickToBottom.value) return
  if (messages.findIndex((message) => message.id === first.id) <= 0) return
  const anchorNode = anchorRow(el)
  if (anchorNode) keepAnchorInPlace(el, anchorNode)
}

provide(pinHarnessMessageKey, (messageId, pinned) => {
  rows.pin(messageId, pinned)
})

onMounted(() => {
  scrollEl.value?.addEventListener('scroll', onScroll, { passive: true })
  if (typeof ResizeObserver !== 'undefined') observer.value = new ResizeObserver(onResize)
  rows.showTail()
  void nextTick(async () => {
    syncObservedMessages()
    await scrollToBottom(true)
    updateRange()
    await loadOlderNearStart()
  })
})
onUnmounted(() => {
  scrollEl.value?.removeEventListener('scroll', onScroll)
  observer.value?.disconnect()
  observedNodes.clear()
  if (resizeFrame) cancelAnimationFrame(resizeFrame)
})
watch(
  [renderEntries, virtualEnabled],
  () => {
    void nextTick(syncObservedMessages)
  },
  { flush: 'post' },
)
watch(
  sortedMessages,
  (messages, previous) => {
    keepPlaceOnPrepend(messages, previous)
    syncMessageIndex(messages)
  },
  { flush: 'sync' },
)
watch(
  () => sortedMessages.value.length,
  () => {
    if (stickToBottom.value) rows.showTail()
    void nextTick(async () => {
      scheduleRangeUpdate()
      if (stickToBottom.value) await scrollToBottom()
      await loadOlderNearStart()
    })
  },
)
watch(
  () => props.summary,
  (summary) => {
    // The sentence arrives after the answer; keep it in view when following the tail.
    if (summary && stickToBottom.value) void scrollToBottom()
  },
)
watch(
  () => props.messages[0]?.session_id ?? null,
  () => {
    stickToBottom.value = true
    rows.reset()
    scrollAnchor.value = null
    rows.showTail()
    void nextTick(() => {
      updateRange()
      void scrollToBottom(true)
    })
  },
)
watch(
  () => sortedMessages.value[sortedMessages.value.length - 1]?.id ?? null,
  () => {
    if (stickToBottom.value) void scrollToBottom()
  },
)
// A prompt just sent is always revealed, even when the reader scrolled up.
watch(
  () => {
    const last = sortedMessages.value[sortedMessages.value.length - 1]
    return last && isOptimisticPrompt(last) ? messageRenderKey(last) : null
  },
  (key) => {
    if (!key) return
    stickToBottom.value = true
    void scrollToBottom(true)
  },
)
</script>

<template>
  <div
    ref="scrollEl"
    class="min-h-0 h-full flex-1 overflow-x-hidden overflow-y-auto px-3 sm:px-6 py-4"
  >
    <div
      v-if="loading && sortedMessages.length === 0"
      class="mx-auto flex w-full max-w-3xl flex-col gap-4"
    >
      <Skeleton class="h-16 w-full" /><Skeleton class="h-24 w-full" /><Skeleton
        class="h-12 w-2/3"
      />
    </div>
    <div
      v-else-if="sortedMessages.length"
      class="relative mx-auto flex w-full max-w-3xl flex-col gap-6"
    >
      <Loader2
        v-if="loadingOlder"
        aria-label="Loading older messages"
        class="absolute inset-x-0 -top-3 mx-auto size-4 animate-spin text-muted-foreground"
      />
      <template
        v-for="entry in renderEntries"
        :key="entry.kind === 'message' ? messageRenderKey(entry.message) : entry.id"
      >
        <div
          v-if="entry.kind === 'spacer'"
          :data-spacer-id="entry.id"
          :style="{ height: `${entry.height}px` }"
          aria-hidden="true"
        />
        <HarnessMessageView
          v-else
          :data-message-id="messageRenderKey(entry.message)"
          :message="entry.message"
          :streaming="entry.message.id === resolvedStreamingId"
          :summary="entry.message.id === lastMessageId ? summary : ''"
          :disabled="disabled"
          :busy="busy"
          @open-subtask="emit('openSubtask', $event)"
          @edit="(messageId, text, selection) => emit('edit', messageId, text, selection)"
          @fork="(messageId) => emit('fork', messageId)"
        />
      </template>
    </div>
    <EmptyState
      v-else-if="loadError"
      :icon="CloudAlert"
      title="Couldn’t load this chat"
      :description="loadError"
      class="h-full"
      data-testid="chat-load-error"
    >
      <template #action>
        <Button variant="outline" size="sm" @click="emit('reload')">Try again</Button>
      </template>
    </EmptyState>
    <div v-else class="flex h-full flex-col items-center justify-center px-6 py-12 text-center">
      <div class="mb-4 text-muted-foreground"><MessageSquare :size="40" /></div>
      <h3 class="mb-1 text-lg font-medium text-foreground">Start a chat</h3>
      <p class="max-w-sm text-sm text-muted-foreground">
        Send a message below to begin a new harness session.
      </p>
    </div>
  </div>
</template>
