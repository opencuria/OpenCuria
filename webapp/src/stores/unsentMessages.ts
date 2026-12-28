/**
 * Messages, steers and edits on their way to the server: each is sent under an
 * id of its own, and its text stays noted until the server has it. The composer
 * of its chat takes back what does not get through.
 */
import { defineStore } from 'pinia'
import { ref, shallowRef, triggerRef } from 'vue'

import type { HarnessMessage, HarnessSteer } from '@opencuria/chat-core/harness'
import {
  UnsentMessages,
  isTurnedAway,
  type HeldText,
  type ReturnedTexts,
  type SendingMessage,
} from '@opencuria/chat-core/unsentMessages'
import { randomUuidV4 } from '@opencuria/chat-core/platformRandom'
import { isUnanswered } from '@opencuria/client/api'
import { STORED_FAMILIES, familyStorage, removeStoredFamily } from '@/lib/browserStorage'
import { omitKeys } from '@/lib/records'

/** A message that is answered sooner shows in its place at once. */
const SHOW_SENDING_AFTER_MS = 1000

/** What the user wrote, with the skills selected for it. */
export interface WrittenMessage {
  prompt: string
  skillIds?: readonly string[] | undefined
}

/** What of the messages on their way shows in place of the server's copies. */
function createShownMessages() {
  /** Messages the server takes long to answer, shown above the composer of their chat. */
  const sending = ref<Record<string, HarnessSteer[]>>({})
  /** The first prompt of a chat being created, by workspace; its transcript shows it. */
  const firstPrompts = ref<Record<string, HarnessMessage>>({})

  /** Show a message on its way into `chat`; returns how to take it away. */
  function showWhileSending(chat: string, { prompt, skillIds = [] }: WrittenMessage): () => void {
    const message: HarnessSteer = {
      id: randomUuidV4(),
      content: prompt,
      skill_ids: [...skillIds],
      client_message_ids: [],
      created_at: new Date().toISOString(),
    }
    const others = () => (sending.value[chat] ?? []).filter((item) => item.id !== message.id)
    const timer = setTimeout(() => {
      sending.value[chat] = [...others(), message]
    }, SHOW_SENDING_AFTER_MS)
    return () => {
      clearTimeout(timer)
      const rest = others()
      if (rest.length === 0) sending.value = omitKeys(sending.value, chat)
      else sending.value[chat] = rest
    }
  }

  /** Show `message` as the first of a chat being created; returns how to take it away. */
  function showFirstPrompt(workspaceId: string, message: HarnessMessage): () => void {
    firstPrompts.value[workspaceId] = message
    return () => {
      if (firstPrompts.value[workspaceId]?.id === message.id)
        firstPrompts.value = omitKeys(firstPrompts.value, workspaceId)
    }
  }

  function clear(): void {
    sending.value = {}
    firstPrompts.value = {}
  }

  return { sending, firstPrompts, showWhileSending, showFirstPrompt, clear }
}

export const useUnsentMessageStore = defineStore('unsentMessages', () => {
  /** Triggered with every change, so composers look for their texts again. */
  const unsent = shallowRef(new UnsentMessages(() => familyStorage(STORED_FAMILIES.unsentMessages)))
  const shown = createShownMessages()

  /**
   * Send `written` into `chat` (see `UnsentMessages`) with `request`. After a
   * rejection the chat's composer takes the text back.
   */
  async function deliver<T>(
    chat: string,
    { prompt, skillIds }: WrittenMessage,
    request: (message: SendingMessage) => Promise<T>,
  ): Promise<T> {
    const message = unsent.value.begin(chat, prompt, skillIds)
    triggerRef(unsent)
    try {
      const result = await request(message)
      unsent.value.sent(chat, message.id)
      return result
    } catch (e: unknown) {
      unsent.value.failed(chat, message.id, isUnanswered(e) || isTurnedAway(e))
      throw e
    } finally {
      triggerRef(unsent)
    }
  }

  /** Keep a text that is neither in a composer nor on its way. */
  function hold(...text: Parameters<UnsentMessages['hold']>): HeldText {
    const held = unsent.value.hold(...text)
    return {
      release: held.release,
      giveBack: () => {
        const isBack = held.giveBack()
        if (isBack) triggerRef(unsent)
        return isBack
      },
    }
  }

  /** A message that cannot be sent now goes back to the composer of `chat`. */
  function giveBack(chat: string, { prompt, skillIds }: WrittenMessage): void {
    hold(chat, prompt, skillIds).giveBack()
  }

  return {
    ...shown,
    deliver,
    hold,
    giveBack,
    /** A message sent into `chat` has no answer yet. */
    isSending: (chat: string): boolean => unsent.value.isSending(chat),
    /** The server shows messages with these ids, see `UnsentMessages.settle`. */
    settle: (chats: readonly string[], ids: ReadonlySet<string>): void => {
      if (unsent.value.settle(chats, ids)) triggerRef(unsent)
    },
    /** What the chat's composer is to take over from its messages, once. */
    takeBack: (chat: string): ReturnedTexts => unsent.value.takeBack(chat),
    /** Forget every text: it must not reach the next user of this tab. */
    clear: (): void => {
      unsent.value.clear()
      shown.clear()
      removeStoredFamily(STORED_FAMILIES.unsentMessages)
      triggerRef(unsent)
    },
  }
})
