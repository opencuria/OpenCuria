/**
 * Queued steers and scheduled messages of the open chat: send, reschedule or
 * withdraw them. A withdrawn message goes back into the composer (see
 * `useReturnedTexts`), which takes the focus to go on with it.
 */
import { useHarnessStore } from '@/stores/harness'

export interface ChatQueueActionsOptions {
  canPrompt: () => boolean
  focusComposer: () => void
}

export function useChatQueueActions(options: ChatQueueActionsOptions) {
  const harness = useHarnessStore()

  /** The open chat when the workspace accepts prompts. */
  function promptableSession(): string | null {
    return options.canPrompt() ? harness.activeSessionId : null
  }

  async function withdraw(request: (sessionId: string) => Promise<boolean>): Promise<void> {
    const sessionId = promptableSession()
    if (!sessionId) return
    const isOut = await request(sessionId)
    if (isOut && harness.activeSessionId === sessionId) options.focusComposer()
  }

  async function sendScheduled(messageId: string): Promise<void> {
    const sessionId = promptableSession()
    if (sessionId) await harness.sendScheduledMessageNow(sessionId, messageId)
  }

  async function rescheduleScheduled(messageId: string, at: Date): Promise<void> {
    const sessionId = promptableSession()
    if (sessionId) await harness.rescheduleMessage(sessionId, messageId, at)
  }

  return {
    withdrawSteer: (steerId: string) =>
      withdraw((sessionId) => harness.withdrawSteer(sessionId, steerId)),
    sendScheduled,
    /** Withdraw a scheduled message to edit it. */
    withdrawScheduled: (messageId: string) =>
      withdraw((sessionId) => harness.withdrawScheduledMessage(sessionId, messageId)),
    rescheduleScheduled,
  }
}
