import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { HarnessSteer } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { newChatOf } from '@opencuria/chat-core/unsentMessages'
import { ConnectionError } from '@opencuria/client/connection'

import { useUnsentMessageStore } from '../unsentMessages'
import { createHarnessState } from './state'
import { createWithdrawals } from './withdrawals'

function steer(id: string): HarnessSteer {
  return {
    ...{ id, content: `Steer ${id}`, skill_ids: [], client_message_ids: [`m-${id}`] },
    created_at: '2026-10-16T10:00:00Z',
  }
}

/** A chat of `ws-1` with two messages waiting in its queue. */
function setup() {
  const state = createHarnessState()
  state.sessions.value = [buildHarnessSession({ id: 'chat', workspace_id: 'ws-1' })]
  state.queuedSteers.value = { chat: [steer('a'), steer('b')] }
  const fetchParts = vi.fn(() => Promise.resolve())
  return { state, fetchParts, withdrawals: createWithdrawals(state, { fetchParts }) }
}

/** What the composer of `chat` takes over. */
const returned = (chat = 'chat') => useUnsentMessageStore().takeBack(chat).text

beforeEach(() => {
  setActivePinia(createPinia())
  useUnsentMessageStore().clear()
})

describe('messages taken out of the queue of a chat', () => {
  it('go back to its composer once the loaded chat no longer has them', () => {
    const { state, fetchParts, withdrawals } = setup()
    const ended = withdrawals.beginWithdrawal('chat', [steer('a')])
    withdrawals.settleWithdrawn('chat')
    expect(fetchParts).not.toHaveBeenCalled()

    // The answer got lost: only the chat can tell.
    ended('unknown')
    withdrawals.settleWithdrawn('other')
    expect(fetchParts).not.toHaveBeenCalled()
    withdrawals.settleWithdrawn('chat')
    expect(fetchParts).toHaveBeenCalledExactlyOnceWith('chat', true, true)

    withdrawals.settleLoadedChat('chat')
    expect(returned()).toBe('')
    state.queuedSteers.value = { chat: [steer('b')] }
    withdrawals.settleLoadedChat('chat')
    expect(returned()).toBe('Steer a')
    withdrawals.settleQueues('chat')
    expect(fetchParts).toHaveBeenCalledTimes(1)
  })

  it('go back as they are when nobody loads the chat any more', () => {
    const { withdrawals } = setup()
    withdrawals.beginStop('chat', [steer('a'), steer('b')])('unknown')
    expect(returned()).toBe('')
    withdrawals.abandonWithdrawals()
    expect(returned()).toBe('Steer a\n\nSteer b')
  })
})

describe('messages that got no answer', () => {
  it.each(['chat', newChatOf('ws-1')])(
    'sent into "%s" are no longer kept once the chat has them',
    async (chat) => {
      const { state, withdrawals } = setup()
      let sent = ''
      const lost = useUnsentMessageStore().deliver(chat, { prompt: 'Hello' }, (message) => {
        sent = message.id
        return Promise.reject(new ConnectionError())
      })
      await expect(lost).rejects.toThrow(ConnectionError)
      state.queuedSteers.value = { chat: [{ ...steer('c'), client_message_ids: [sent] }] }
      withdrawals.settleQueues('chat')
      expect(returned(chat)).toBe('')
    },
  )

  it('stay with a chat of another workspace', async () => {
    const { withdrawals } = setup()
    const other = newChatOf('ws-2')
    const lost = useUnsentMessageStore().deliver(other, { prompt: 'Hello' }, () =>
      Promise.reject(new ConnectionError()),
    )
    await expect(lost).rejects.toThrow(ConnectionError)
    withdrawals.settleQueues('chat')
    expect(returned(other)).toBe('Hello')
  })
})
