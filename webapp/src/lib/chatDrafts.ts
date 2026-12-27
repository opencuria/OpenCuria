/** What is typed in the composers and not sent yet, per chat and engine. */
import { createChatInputCache } from '@opencuria/chat-core/chatInputCache'
import { STORED_FAMILIES, familyStorage, removeStoredFamily } from './browserStorage'

/** Drafts live in this tab: they survive a reload, not closing the tab. */
const storage = familyStorage(STORED_FAMILIES.chatInput)

export const chatDrafts = createChatInputCache(() =>
  typeof window === 'undefined' ? null : storage,
)

/** Forget every draft: it must not reach the next user of this tab. */
export function clearChatDrafts(): void {
  removeStoredFamily(STORED_FAMILIES.chatInput)
}
