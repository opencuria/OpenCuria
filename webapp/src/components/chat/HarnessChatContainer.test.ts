import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import HarnessChatContainer from './HarnessChatContainer.vue'
import type { HarnessMessage } from '@opencuria/chat-core/harness'
import { nth } from '@/components/queries.fixtures'

function makeMessage(overrides: Partial<HarnessMessage> = {}): HarnessMessage {
  return {
    id: 'msg-1',
    session_id: 'session-1',
    role: 'user',
    content: 'hello',
    parts: [],
    ...overrides,
  }
}

const HarnessMessageViewStub = {
  name: 'HarnessMessageView',
  props: ['message', 'streaming'],
  template:
    '<div :data-message-id="message.id" :data-streaming="streaming ? \'1\' : \'0\'">{{ message.content }}</div>',
}

describe('HarnessChatContainer', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })
  it('says why the chat is not there instead of offering a new one', async () => {
    const wrapper = mount(HarnessChatContainer, {
      props: { messages: [], loadError: 'The server did not answer.' },
    })
    expect(wrapper.text()).toContain('The server did not answer.')
    expect(wrapper.text()).not.toContain('Start a chat')
    await wrapper.get('[data-testid="chat-load-error"] button').trigger('click')
    expect(wrapper.emitted('reload')).toHaveLength(1)
  })

  it('keeps a local message without created_at at the end', () => {
    const wrapper = mount(HarnessChatContainer, {
      props: {
        messages: [
          makeMessage({
            id: 'older-user',
            content: 'older',
            created_at: '2026-03-29T10:00:00.000Z',
          }),
          makeMessage({
            id: 'older-assistant',
            role: 'assistant',
            content: 'previous reply',
            created_at: '2026-03-29T10:00:01.000Z',
          }),
          makeMessage({
            id: 'local-user',
            content: 'follow up',
          }),
        ],
      },
      global: {
        stubs: {
          HarnessMessageView: HarnessMessageViewStub,
        },
      },
    })

    const ids = wrapper
      .findAll('[data-message-id]')
      .map((node) => node.attributes('data-message-id'))
    expect(ids).toEqual(['older-user', 'older-assistant', 'local-user'])
  })

  it('sorts by backend position before creation time', () => {
    const wrapper = mount(HarnessChatContainer, {
      props: {
        messages: [
          makeMessage({
            id: 'b',
            content: 'b',
            position: 1,
            created_at: '2026-03-29T10:00:00.000Z',
          }),
          makeMessage({
            id: 'a',
            content: 'a',
            position: 0,
            created_at: '2026-03-29T10:00:05.000Z',
          }),
        ],
      },
      global: {
        stubs: {
          HarnessMessageView: HarnessMessageViewStub,
        },
      },
    })

    const ids = wrapper
      .findAll('[data-message-id]')
      .map((node) => node.attributes('data-message-id'))
    expect(ids).toEqual(['a', 'b'])
  })

  it('bounds transcript DOM for long histories while retaining all messages in memory', () => {
    const messages = Array.from({ length: 100 }, (_, index) =>
      makeMessage({ id: `message-${String(index)}`, position: index }),
    )
    const wrapper = mount(HarnessChatContainer, {
      props: { messages },
      global: { stubs: { HarnessMessageView: HarnessMessageViewStub } },
    })
    expect(wrapper.findAll('[data-message-id]').length).toBeLessThan(40)
    expect(messages).toHaveLength(100)
  })

  it("keeps a sent prompt's row when the server copy replaces it", async () => {
    const prompt = makeMessage({
      id: 'local-user-1',
      client_key: 'local-user-1',
      content: 'ship it',
      created_at: '2026-11-17T10:00:00.000Z',
    })
    const wrapper = mount(HarnessChatContainer, {
      props: { messages: [makeMessage({ id: 'u1', position: 0 }), prompt] },
      global: { stubs: { HarnessMessageView: HarnessMessageViewStub } },
    })
    const before = nth(wrapper.findAllComponents({ name: 'HarnessMessageView' }), 1)
    expect(before.props('message').id).toBe('local-user-1')

    await wrapper.setProps({
      messages: [
        makeMessage({ id: 'u1', position: 0 }),
        { ...prompt, id: 'u2', position: 1 },
        makeMessage({ id: 'a2', role: 'assistant', content: '', position: 2 }),
      ],
    })

    const after = nth(wrapper.findAllComponents({ name: 'HarnessMessageView' }), 1)
    expect(after.props('message').id).toBe('u2')
    expect(after.vm).toBe(before.vm)
    wrapper.unmount()
  })

  it('marks only the live turn streaming via message id (fresh empty assistant)', () => {
    const wrapper = mount(HarnessChatContainer, {
      props: {
        streamingMessageId: 'assistant-fresh',
        messages: [
          makeMessage({ id: 'user-1', content: 'first', created_at: '2026-03-29T10:00:00.000Z' }),
          makeMessage({
            id: 'assistant-old',
            role: 'assistant',
            content: 'previous reply',
            created_at: '2026-03-29T10:00:01.000Z',
          }),
          makeMessage({ id: 'user-2', content: 'second', created_at: '2026-03-29T10:00:02.000Z' }),
          makeMessage({
            id: 'assistant-fresh',
            role: 'assistant',
            content: '',
            created_at: '2026-03-29T10:00:03.000Z',
          }),
        ],
      },
      global: {
        stubs: {
          HarnessMessageView: HarnessMessageViewStub,
        },
      },
    })

    const flags = wrapper.findAll('[data-message-id]').map((node) => ({
      id: node.attributes('data-message-id'),
      streaming: node.attributes('data-streaming'),
    }))
    // The previous answer never shows the cursor while the fresh empty
    // turn streams (Thinking renders inside the fresh turn instead).
    expect(flags).toEqual([
      { id: 'user-1', streaming: '0' },
      { id: 'assistant-old', streaming: '0' },
      { id: 'user-2', streaming: '0' },
      { id: 'assistant-fresh', streaming: '1' },
    ])
  })

  it('never marks a completed turn streaming, even with a stale anchor', () => {
    const wrapper = mount(HarnessChatContainer, {
      props: {
        streamingMessageId: 'assistant-old',
        messages: [
          makeMessage({
            id: 'assistant-old',
            role: 'assistant',
            content: 'done',
            completed_at: '2026-03-29T10:00:01.000Z',
          }),
          makeMessage({
            id: 'assistant-new',
            role: 'assistant',
            content: '',
          }),
        ],
      },
      global: {
        stubs: {
          HarnessMessageView: HarnessMessageViewStub,
        },
      },
    })

    const flags = wrapper.findAll('[data-message-id]').map((node) => ({
      id: node.attributes('data-message-id'),
      streaming: node.attributes('data-streaming'),
    }))
    expect(flags.every((flag) => flag.streaming === '0')).toBe(true)
  })
})
