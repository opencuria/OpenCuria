/**
 * "Send later" for a chat that does not exist yet: a one-time scheduled task
 * starts it with the composer's draft at the chosen time.
 */
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import { formatSendTime, sendLaterTaskInput } from '@opencuria/chat-core/sendLater'
import { unlessSent } from '@opencuria/client/api'
import { deliveryError } from '@opencuria/client/failures'
import { useNotificationStore } from '@/stores/notifications'
import { useScheduledTaskStore } from '@/stores/scheduledTasks'
import { useUnsentMessageStore } from '@/stores/unsentMessages'

/** The composer's draft of a new chat: everything but the time. */
export type NewChatDraft = Omit<Parameters<typeof sendLaterTaskInput>[0], 'at' | 'timeZone'>

/**
 * Schedule `draft` to start as a new chat at `at`. Resolves `true` once the
 * server has it; after an error toast the draft is back in its composer.
 */
export async function scheduleNewChat(draft: NewChatDraft, at: Date): Promise<boolean> {
  const notifications = useNotificationStore()
  const unsent = useUnsentMessageStore()
  const chat = newChatOf(draft.workspaceId)
  const answered = unsent.showWhileSending(chat, draft)
  try {
    const task = await unsent.deliver(chat, draft, ({ id }) =>
      unlessSent(
        useScheduledTaskStore().create({
          ...sendLaterTaskInput({ ...draft, at }),
          client_message_id: id,
        }),
      ),
    )
    // Null when an earlier try started the chat already, which the sidebar shows.
    if (task) notifications.success('New chat scheduled', formatSendTime(at))
    else notifications.info('The chat has started already.')
    return true
  } catch (e: unknown) {
    notifications.error('Scheduling failed', deliveryError(e))
    return false
  } finally {
    answered()
  }
}
