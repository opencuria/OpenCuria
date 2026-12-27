/**
 * Harness conversations Pinia store.
 *
 * Powers root-session navigation and attention indicators.
 * Unread state is sourced from backend `last_read_at` / `manual_unread_at`.
 * Pending permission/question gates set `needs_attention`.
 * Order and displayed times use `last_message_at` (last completed
 * user or assistant message), not `updated_at`.
 */

import { defineStore } from 'pinia'
import { computed, ref, type Ref } from 'vue'

import type {
  HarnessAttentionKind,
  HarnessConversation,
  HarnessSessionStatus,
} from '@opencuria/chat-core/harness'
import {
  listHarnessConversations,
  markHarnessSessionRead,
  markHarnessSessionUnread,
} from '@/services/harness.api'
import { loadFailure } from '@opencuria/client/failures'
import { activeOrganizationId } from '@/lib/storedSession'

const ATTENTION_REFRESH_MS = 300

function organizationContext(): string {
  return activeOrganizationId() ?? ''
}

const byLastMessage = (a: HarnessConversation, b: HarnessConversation) =>
  new Date(b.last_message_at).getTime() - new Date(a.last_message_at).getTime()

interface FeedState {
  /** Changes with every list request and organization switch. */
  generation: number
  /** Organization the listed conversations belong to. */
  context: string
  /** Its conversations were loaded once. */
  shown: boolean
  /** Organization whose request currently drives `loading`. */
  activeFetchContext: string | null
  attentionRefreshTimer: ReturnType<typeof setTimeout> | null
}

/**
 * Root conversations of the active organization. One list request per
 * organization is in flight at a time; `generation` changes with every new
 * request or organization, so older responses are dropped.
 */
function createConversationFeed() {
  const conversations = ref<HarnessConversation[]>([])
  const loading = ref(false)
  const error = ref<string | null>(null)
  const feed: FeedState = {
    generation: 0,
    context: organizationContext(),
    shown: false,
    activeFetchContext: null,
    attentionRefreshTimer: null,
  }
  const fetchFlights = new Map<string, Promise<HarnessConversation[]>>()

  /** Another organization: forget its list and the requests for the previous one. */
  function followContext(context: string): void {
    if (context === feed.context) return
    feed.context = context
    feed.shown = false
    feed.generation += 1
    fetchFlights.clear()
    conversations.value = []
    error.value = null
  }

  function flightFor(context: string): Promise<HarnessConversation[]> {
    const existing = fetchFlights.get(context)
    if (existing) return existing
    const generation = ++feed.generation
    const flight = listHarnessConversations()
      .then((raw) => {
        if (generation === feed.generation && context === organizationContext())
          conversations.value = raw.sort(byLastMessage)
        return raw
      })
      .finally(() => {
        if (fetchFlights.get(context) === flight) fetchFlights.delete(context)
      })
    fetchFlights.set(context, flight)
    return flight
  }

  async function fetchConversations(): Promise<void> {
    const context = organizationContext()
    followContext(context)
    const flight = flightFor(context)
    const generation = feed.generation
    feed.activeFetchContext = context
    loading.value = true
    const current = () => generation === feed.generation && context === organizationContext()
    try {
      await flight
      // Cleared only on success so a failing background refresh does not blink.
      if (current()) {
        feed.shown = true
        error.value = null
      }
    } catch (e: unknown) {
      if (current()) error.value = loadFailure(e, 'Failed to load conversations', feed.shown)
    } finally {
      if (generation === feed.generation && feed.activeFetchContext === context) {
        loading.value = false
        feed.activeFetchContext = null
      }
    }
  }

  function scheduleAttentionRefresh(): void {
    if (feed.attentionRefreshTimer) clearTimeout(feed.attentionRefreshTimer)
    feed.attentionRefreshTimer = setTimeout(async () => {
      feed.attentionRefreshTimer = null
      const context = organizationContext()
      const generation = feed.generation
      const pending = fetchFlights.get(context)
      // A pre-invalidation response cannot satisfy this refresh, even if it fails.
      if (pending) await pending.catch(() => undefined)
      if (context === organizationContext() && generation === feed.generation) {
        void fetchConversations()
      }
    }, ATTENTION_REFRESH_MS)
  }

  return { conversations, loading, error, fetchConversations, scheduleAttentionRefresh }
}

type ConversationRow = Pick<HarnessConversation, 'unread' | 'manual_unread'>

/** Read and unread marks apply at once and roll back when the server refuses them. */
function createReadMarks(conversations: Ref<HarnessConversation[]>) {
  const markReadFlights = new Map<string, Promise<boolean>>()
  const markUnreadFlights = new Map<string, Promise<void>>()

  /** Set both marks on the listed row and return a rollback to the previous marks. */
  function mark(sessionId: string, unread: boolean) {
    const conv = conversations.value.find((row) => row.session_id === sessionId)
    const previous: ConversationRow = {
      unread: conv?.unread ?? false,
      manual_unread: conv?.manual_unread ?? false,
    }
    if (conv) {
      conv.unread = unread
      conv.manual_unread = unread
    }
    const rollback = () => {
      if (conv && conversations.value.includes(conv)) Object.assign(conv, previous)
    }
    return { previous, rollback }
  }

  async function markAsRead(sessionId: string, force = false): Promise<boolean> {
    const existing = markReadFlights.get(sessionId)
    if (existing) {
      if (!force) return existing
      return existing.then((persisted) => persisted || markAsRead(sessionId, true))
    }
    const { previous, rollback } = mark(sessionId, false)
    if (!force && !previous.unread && !previous.manual_unread) return true
    const flight = markHarnessSessionRead(sessionId)
      .then(() => true)
      .catch(() => {
        rollback()
        return false
      })
      .finally(() => {
        if (markReadFlights.get(sessionId) === flight) markReadFlights.delete(sessionId)
      })
    markReadFlights.set(sessionId, flight)
    return flight
  }

  async function markAsUnread(sessionId: string): Promise<void> {
    const existing = markUnreadFlights.get(sessionId)
    if (existing) return existing
    const { rollback } = mark(sessionId, true)
    const flight = markHarnessSessionUnread(sessionId)
      .catch(rollback)
      .finally(() => {
        if (markUnreadFlights.get(sessionId) === flight) markUnreadFlights.delete(sessionId)
      })
    markUnreadFlights.set(sessionId, flight)
    return flight
  }

  return { markAsRead, markAsUnread }
}

export const useHarnessConversationStore = defineStore('harnessConversations', () => {
  const feed = createConversationFeed()
  const { conversations, fetchConversations, scheduleAttentionRefresh } = feed

  const uniqueWorkspaceIds = computed(() => [
    ...new Set(conversations.value.map((conv) => conv.workspace_id)),
  ])

  const attentionCount = computed(
    () => conversations.value.filter((row) => row.needs_attention).length,
  )

  function updateSessionStatus(
    sessionId: string,
    status: HarnessSessionStatus,
    viewed = false,
  ): void {
    const conv = conversations.value.find((row) => row.session_id === sessionId)
    // Backend root invalidations discover new roots; child status events are not in this feed.
    if (!conv) return
    if (conv.status !== status) scheduleAttentionRefresh()
    conv.status = status
    if (!conv.manual_unread) conv.unread = status === 'idle' && !viewed
  }

  function setAttention(sessionId: string, kind: 'permission' | 'question'): void {
    const conv = conversations.value.find((row) => row.session_id === sessionId)
    if (!conv) {
      void fetchConversations()
      return
    }
    conv.needs_attention = true
    conv.attention_kind = mergeAttentionKind(conv.attention_kind, kind)
  }

  function clearAttention(sessionId: string): void {
    scheduleAttentionRefresh()
    const conv = conversations.value.find((row) => row.session_id === sessionId)
    if (!conv) return
    conv.needs_attention = false
    conv.attention_kind = ''
  }

  return {
    ...feed,
    uniqueWorkspaceIds,
    attentionCount,
    ...createReadMarks(conversations),
    updateSessionStatus,
    setAttention,
    clearAttention,
  }
})

function mergeAttentionKind(
  current: HarnessAttentionKind | undefined,
  next: 'permission' | 'question',
): HarnessAttentionKind {
  if (!current || current === next) return next
  return 'both'
}
