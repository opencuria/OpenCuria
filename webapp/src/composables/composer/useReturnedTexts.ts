/**
 * What was sent from the composer's chat but did not get through, or was taken
 * out of its queue, goes on in the chat's draft; it leaves again once the chat
 * shows that it did arrive.
 */
import { onBeforeUnmount, watch } from 'vue'
import type { ReturnedTexts } from '@opencuria/chat-core/unsentMessages'
import { useHarnessStore } from '@/stores/harness'
import { useUnsentMessageStore } from '@/stores/unsentMessages'

/** Call once the composer shows its draft; `chat` is a key of `UnsentMessages`. */
export function useReturnedTexts(chat: () => string, revise: (texts: ReturnedTexts) => void): void {
  const harness = useHarnessStore()
  const unsentMessages = useUnsentMessageStore()

  watch(
    chat,
    (shown) => {
      harness.composerChat = shown
    },
    { immediate: true },
  )
  onBeforeUnmount(() => {
    harness.composerChat = null
  })

  // The store hands each text out once: after the render, when the composer has
  // changed to the draft of its chat.
  watch(
    () => unsentMessages.takeBack(chat()),
    (texts) => {
      revise(texts)
    },
    { immediate: true, flush: 'post' },
  )
}
