/**
 * Queued steers and scheduled messages of the open chat: send, reschedule or
 * withdraw them; a withdrawn message goes back into the composer.
 */
import { restoredDraft } from '@opencuria/chat-core/restoredDraft'
import { useHarnessStore } from '@/stores/harness'

/** Options of the composer's `setPrompt` for restored text. */
interface RestoreOptions {
  append: true
  focus: true
  skillIds: string[]
}

export interface ChatQueueActionsOptions {
  canPrompt: () => boolean
  restore(text: string, options: RestoreOptions): void
}

export function useChatQueueActions(options: ChatQueueActionsOptions) {
  const harness = useHarnessStore()

  /** The open chat when the workspace accepts prompts. */
  function promptableSession(): string | null {
    return options.canPrompt() ? harness.activeSessionId : null
  }

  async function withdrawSteer(steerId: string): Promise<void> {
    const sessionId = promptableSession()
    if (!sessionId) return
    const steer = await harness.withdrawSteer(sessionId, steerId)
    if (steer && harness.activeSessionId === sessionId) {
      const { text, skillIds } = restoredDraft([steer])
      options.restore(text, { append: true, focus: true, skillIds })
    }
  }

  async function sendScheduled(messageId: string): Promise<void> {
    const sessionId = promptableSession()
    if (sessionId) await harness.sendScheduledMessageNow(sessionId, messageId)
  }

  /** Withdraw a scheduled message back into the composer to edit it. */
  async function withdrawScheduled(messageId: string): Promise<void> {
    const sessionId = promptableSession()
    if (!sessionId) return
    const message = await harness.withdrawScheduledMessage(sessionId, messageId)
    if (message && harness.activeSessionId === sessionId) {
      options.restore(message.content, { append: true, focus: true, skillIds: message.skillIds })
    }
  }

  async function rescheduleScheduled(messageId: string, at: Date): Promise<void> {
    const sessionId = promptableSession()
    if (sessionId) await harness.rescheduleMessage(sessionId, messageId, at)
  }

  return { withdrawSteer, sendScheduled, withdrawScheduled, rescheduleScheduled }
}
