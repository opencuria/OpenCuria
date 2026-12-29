/**
 * The transcript the chat panel shows for its workspace: the open chat, one that
 * is still to be loaded, or a new one.
 */
import { computed } from 'vue'
import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'

export function useChatTranscript(workspaceId: () => string, isAwaitingChat: () => boolean) {
  const harness = useHarnessStore()
  const unsentMessages = useUnsentMessageStore()

  /**
   * Deterministic per-turn streaming anchor: the running (not completed)
   * assistant of the busy session. The container matches by message id so
   * the cursor/Thinking render only on the fresh turn, never on the
   * previous answer.
   */
  const streamingMessageId = computed(() => {
    const session = harness.activeSession
    if (session?.status !== 'busy') return null
    const messages = harness.activeMessages
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      const message = messages[i]
      if (
        message?.role === 'assistant' &&
        message.completed_at == null &&
        message.session_id === session.id
      ) {
        return message.id
      }
    }
    return null
  })

  /** The open chat, or a new chat's prompt while the server creates the chat. */
  const messages = computed(() => {
    if (harness.activeSessionId) return harness.activeMessages
    if (isAwaitingChat()) return []
    const pending = unsentMessages.firstPrompts[workspaceId()]
    return pending ? [pending] : []
  })

  /** The open chat has nothing to show, not even that it is empty. */
  const isUnloaded = computed(() => {
    const sessionId = harness.activeSessionId
    return sessionId !== null && !harness.messagesBySession[sessionId]
  })

  /** Why the open chat could not be loaded; null while it is still asked for. */
  const loadError = computed(() =>
    isUnloaded.value ? (harness.loadErrors[harness.activeSessionId ?? ''] ?? null) : null,
  )

  /** Skeleton only until the workspace and the chat are there (never over chat). */
  const loading = computed(
    () =>
      (harness.loading || isAwaitingChat() || isUnloaded.value) &&
      !loadError.value &&
      messages.value.length === 0,
  )

  return { streamingMessageId, messages, loading, loadError }
}
