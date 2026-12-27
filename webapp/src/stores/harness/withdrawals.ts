/** What a chat says about the texts this client keeps for it until they arrived. */

import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import {
  WithdrawnMessages,
  messageIds,
  type LoadedChat,
} from '@opencuria/chat-core/withdrawnMessages'
import { useUnsentMessageStore } from '../unsentMessages'
import type { HarnessActions, HarnessState } from './state'

export function createWithdrawals(
  state: HarnessState,
  harness: Pick<HarnessActions, 'fetchParts'>,
) {
  /** Messages being taken out of a queue; the server forgets their text with that. */
  const withdrawn = new WithdrawnMessages(() => useUnsentMessageStore())

  function shownChat(sessionId: string): LoadedChat {
    return {
      messages: state.messagesBySession.value[sessionId] ?? [],
      steers: state.queuedSteers.value[sessionId] ?? [],
      scheduled: state.scheduledMessages.value[sessionId] ?? [],
    }
  }

  /** Messages the chat shows arrived, also those that got no answer. */
  function settleSent(sessionId: string): void {
    const session = state.sessions.value.find((item) => item.id === sessionId)
    const chats = session ? [sessionId, newChatOf(session.workspace_id)] : [sessionId]
    useUnsentMessageStore().settle(chats, messageIds(shownChat(sessionId)))
  }

  /** The chat was loaded: what left its queues unsent goes back to its composer. */
  function settleLoadedChat(sessionId: string): void {
    withdrawn.settle(sessionId, shownChat(sessionId))
    settleSent(sessionId)
  }

  /** Load the chat when it has to tell what became of messages taken out of its queues. */
  function settleWithdrawn(sessionId: string): void {
    if (withdrawn.waits(sessionId)) void harness.fetchParts(sessionId, true, true)
  }

  return {
    beginWithdrawal: withdrawn.begin.bind(withdrawn),
    beginStop: withdrawn.beginStop.bind(withdrawn),
    watchStop: withdrawn.watchStop.bind(withdrawn),
    settleLoadedChat,
    /** A queue changed: messages arrived in it or left it. */
    settleQueues: (sessionId: string): void => {
      settleSent(sessionId)
      settleWithdrawn(sessionId)
    },
    settleWithdrawn,
    /** Nobody loads the chats any more: their texts go back as they are. */
    abandonWithdrawals: (): void => {
      withdrawn.abandon()
    },
  }
}
