import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import type { HarnessId } from '@opencuria/chat-core/harness'
import type { ChatInputScope } from '@opencuria/chat-core/chatInputCache'
import { chatDrafts } from '@/lib/chatDrafts'

/** The draft of one composer's chat. */
export function useChatInputCache(
  workspaceId: MaybeRefOrGetter<string>,
  chatId?: MaybeRefOrGetter<string | null | undefined>,
  harnessId?: MaybeRefOrGetter<HarnessId | null | undefined>,
) {
  const scope = computed<ChatInputScope>(() => ({
    workspaceId: toValue(workspaceId),
    sessionId: toValue(chatId) ?? null,
    harnessId: toValue(harnessId) ?? null,
  }))

  return {
    loadFromCache: (): string => chatDrafts.load(scope.value),
    saveToCache: (text: string): void => {
      chatDrafts.save(scope.value, text)
    },
    clearCache: (): void => {
      chatDrafts.clear(scope.value)
    },
    /** `text` leaves the chat's draft for that of another engine; returns the draft there. */
    moveToEngine: (engine: HarnessId, text: string): string =>
      chatDrafts.move(scope.value, { ...scope.value, harnessId: engine }, text),
  }
}
