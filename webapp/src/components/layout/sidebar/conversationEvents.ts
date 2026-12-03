/** What a conversation row reports to its list: open, rename, delete and read state. */
import type { HarnessConversation } from '@opencuria/chat-core/harness'

export interface ConversationEvents {
  select: [conversation: HarnessConversation]
  rename: [conversation: HarnessConversation, title: string]
  delete: [conversation: HarnessConversation]
  'mark-read': [conversation: HarnessConversation]
  'mark-unread': [conversation: HarnessConversation]
}
