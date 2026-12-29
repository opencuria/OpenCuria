import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { computed } from 'vue'
import { ApiRequestError } from '@opencuria/client/api'

import { STORED_FAMILIES, readStored, storedFamilyKey } from '@/lib/browserStorage'
import { useUnsentMessageStore } from './unsentMessages'

const HI = { prompt: 'Hi', skillIds: ['skill-1'] }
const NOTHING = { text: '', skillIds: [], arrived: [] }

beforeEach(() => {
  setActivePinia(createPinia())
})

function storedMessages(chat: string): string | null {
  return readStored(storedFamilyKey(STORED_FAMILIES.unsentMessages, chat))
}

describe('deliver', () => {
  it('forgets a message once the server has it', async () => {
    const store = useUnsentMessageStore()
    await expect(store.deliver('s1', HI, ({ id }) => Promise.resolve(id))).resolves.toEqual(
      expect.any(String),
    )
    expect(store.takeBack('s1')).toEqual(NOTHING)
    expect(storedMessages('s1')).toBeNull()
  })

  /** Send the message through tries that fail with `errors`; the ids of all tries. */
  async function sentAs(...errors: Error[]): Promise<string[]> {
    const store = useUnsentMessageStore()
    const ids: string[] = []
    for (const error of errors) {
      const failing = store.deliver('s1', HI, ({ id }) => {
        ids.push(id)
        return Promise.reject(error)
      })
      await expect(failing).rejects.toBe(error)
    }
    ids.push(await store.deliver('s1', HI, ({ id }) => Promise.resolve(id)))
    return ids
  }

  const LOST = new ApiRequestError(502, 'Bad Gateway')
  const REFUSED = new ApiRequestError(409, 'The run was interrupted', 'execution_interrupted')

  it.each([
    ['got no answer', [LOST]],
    ['got no answer before the sign-in ended', [LOST, new ApiRequestError(401, 'Expired')]],
    ['got no answer before too many requests', [LOST, new ApiRequestError(429, 'Slow down')]],
    ['met a failing server', [new ApiRequestError(500, 'Internal Server Error')]],
  ])('sends a message that %s again under the same id', async (_name, errors) => {
    expect(new Set(await sentAs(...errors)).size).toBe(1)
  })

  it('sends a message the server refused under a new id', async () => {
    const [lost, refused, sent] = await sentAs(LOST, REFUSED)
    expect(refused).toBe(lost)
    expect(sent).not.toBe(refused)
  })

  it('keeps the text over a reload until a composer takes it back', () => {
    void useUnsentMessageStore().deliver('s1', HI, () => new Promise(() => undefined))
    expect(useUnsentMessageStore().takeBack('s1')).toEqual(NOTHING)
    setActivePinia(createPinia())
    expect(useUnsentMessageStore().takeBack('s1')).toEqual({
      text: 'Hi',
      skillIds: ['skill-1'],
      arrived: [],
    })
    expect(useUnsentMessageStore().takeBack('s1')).toEqual(NOTHING)
  })

  it('tells per chat whether a message is on its way', async () => {
    const store = useUnsentMessageStore()
    const sending = computed(() => [store.isSending('s1'), store.isSending('s2')])
    let fail!: (reason: Error) => void
    const delivery = store.deliver(
      's1',
      HI,
      () => new Promise((_resolve, reject) => (fail = reject)),
    )
    expect(sending.value).toEqual([true, false])
    fail(new Error('Refused'))
    await expect(delivery).rejects.toThrow('Refused')
    expect(sending.value).toEqual([false, false])
  })
})

describe('texts without a message', () => {
  it('gives a text back to the composer that waits for it', () => {
    const store = useUnsentMessageStore()
    const returned = computed(() => store.takeBack('s1').text)
    expect(returned.value).toBe('')
    const held = store.hold('s1', 'Held', [], ['id-1'])
    expect(returned.value).toBe('')
    expect(held.giveBack()).toBe(true)
    expect(returned.value).toBe('Held')
    // The chat shows the message after all: the composer takes the text out again.
    store.settle(['s1'], new Set(['id-1']))
    expect(store.takeBack('s1')).toEqual({ ...NOTHING, arrived: ['Held'] })
  })

  it('does not give back a text that is released', () => {
    const store = useUnsentMessageStore()
    const held = store.hold('s1', 'Held')
    held.release()
    expect(held.giveBack()).toBe(false)
    expect(store.takeBack('s1')).toEqual(NOTHING)
  })
})

describe('messages the server takes long to answer', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  function setup() {
    const store = useUnsentMessageStore()
    const shown = () =>
      Object.fromEntries(
        Object.entries(store.sending).map(([chat, messages]) => [
          chat,
          messages.map((message) => message.content),
        ]),
      )
    return { store, shown }
  }

  it('says nothing about a message that is answered at once', () => {
    const { store, shown } = setup()
    const answered = store.showWhileSending('s1', HI)
    vi.advanceTimersByTime(999)
    answered()
    vi.advanceTimersByTime(10_000)
    expect(shown()).toEqual({})
  })

  it('shows a message that takes longer until it is answered', () => {
    const { store, shown } = setup()
    const answered = store.showWhileSending('s1', HI)
    vi.advanceTimersByTime(1000)
    expect(store.sending['s1']).toMatchObject([{ content: 'Hi', skill_ids: ['skill-1'] }])
    answered()
    expect(shown()).toEqual({})
  })

  it('keeps the other messages, of this chat and of others', () => {
    const { store, shown } = setup()
    const answered = store.showWhileSending('s1', { prompt: 'Same text' })
    store.showWhileSending('s1', { prompt: 'Same text' })
    store.showWhileSending('s2', { prompt: 'Write the notes' })
    vi.advanceTimersByTime(1000)
    expect(shown()).toEqual({ s1: ['Same text', 'Same text'], s2: ['Write the notes'] })
    answered()
    expect(shown()).toEqual({ s1: ['Same text'], s2: ['Write the notes'] })
  })

  it('forgets everything for the next user of the tab', () => {
    const { store, shown } = setup()
    store.showWhileSending('s1', HI)
    store.giveBack('s1', HI)
    vi.advanceTimersByTime(1000)
    store.clear()
    expect(shown()).toEqual({})
    expect(store.takeBack('s1')).toEqual(NOTHING)
    expect(storedMessages('s1')).toBeNull()
  })
})
