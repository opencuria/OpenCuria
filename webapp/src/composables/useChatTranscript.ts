/** The transcript the chat panel shows for its workspace. */
import { computed } from 'vue'
import { useHarnessStore } from '@/stores/harness'

export function useChatTranscript(workspaceId: () => string) {
  const harness = useHarnessStore()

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
    const pending = harness.pendingPrompts[workspaceId()]
    return pending ? [pending] : []
  })

  /** Skeleton only for the true initial workspace load (never over chat). */
  const loading = computed(() => harness.loading && messages.value.length === 0)

  return { streamingMessageId, messages, loading }
}
