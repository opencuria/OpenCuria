import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import { FakeResizeObserver } from '@/components/observers.fixtures'
import { present } from '@/components/queries.fixtures'
import type { HarnessMessage } from '@opencuria/chat-core/harness'
import HarnessChatContainer from './HarnessChatContainer.vue'

const VIEWPORT = 500
const ROW = 400

function message(position: number): HarnessMessage {
  const id = `m${String(position)}`
  return { id, session_id: 'session-1', role: 'user', content: id, parts: [], position }
}

function range(start: number, end: number): HarnessMessage[] {
  return Array.from({ length: end - start }, (_, index) => message(start + index))
}

/** A transcript of `ROW` high rows holding the messages from `start` to 10. */
async function mountTranscript(start: number, pages: number[]) {
  const starts = [...pages]
  const loadOlder = vi.fn(async () => {
    await Promise.resolve()
    await wrapper.setProps({ messages: range(starts.shift() ?? start, 10) })
  })
  const layout = { top: 0 }
  const wrapper = mount(HarnessChatContainer, {
    props: { messages: [], loadOlder: () => (starts.length ? loadOlder() : null) },
    global: { stubs: { HarnessMessageView: { template: '<div />' } } },
  })
  const scroller = present(wrapper.element)
  const rows = () => [...scroller.querySelectorAll('[data-message-id]')]
  Object.defineProperties(scroller, {
    clientHeight: { get: () => VIEWPORT },
    scrollHeight: { get: () => rows().length * ROW },
    scrollTop: {
      get: () => layout.top,
      set: (top: number) => {
        layout.top = Math.max(0, Math.min(top, rows().length * ROW - VIEWPORT))
      },
    },
  })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const index = rows().indexOf(this)
    return index < 0
      ? new DOMRect(0, 0, 100, VIEWPORT)
      : new DOMRect(0, index * ROW - layout.top, 100, ROW)
  })
  await wrapper.setProps({ messages: range(start, 10) })
  await flushPromises()
  function scroll(top: number): void {
    layout.top = top
    scroller.dispatchEvent(new Event('scroll'))
  }
  const topOf = (id: string) =>
    present(
      rows().find((row) => row.getAttribute('data-message-id') === id),
    ).getBoundingClientRect().top
  return { wrapper, layout, loadOlder, scroll, topOf }
}

describe('HarnessChatContainer older messages', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('loads them only when the reader comes near the first message', async () => {
    const { wrapper, loadOlder, scroll, topOf } = await mountTranscript(4, [1])
    expect(loadOlder).not.toHaveBeenCalled()
    scroll(1200)
    expect(loadOlder).not.toHaveBeenCalled()

    scroll(900)
    const before = topOf('m6')
    await flushPromises()
    expect(loadOlder).toHaveBeenCalledTimes(1)
    // Three rows came in front; what the reader looks at stayed in place.
    expect(topOf('m6')).toBe(before)
    wrapper.unmount()
  })

  it('fills the space above a short tail page by page and stays at the end', async () => {
    const { wrapper, layout, loadOlder } = await mountTranscript(8, [7, 3])
    expect(loadOlder).toHaveBeenCalledTimes(2)
    expect(layout.top).toBe(7 * ROW - VIEWPORT)
    wrapper.unmount()
  })

  it('shows that older messages are on their way', async () => {
    const wrapper = mount(HarnessChatContainer, {
      props: { messages: range(0, 3), loadOlder: () => new Promise<void>(() => undefined) },
      global: { stubs: { HarnessMessageView: { template: '<div />' } } },
    })
    await flushPromises()
    expect(wrapper.find('[aria-label="Loading older messages"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('stops asking when a page adds nothing', async () => {
    const { wrapper, loadOlder } = await mountTranscript(8, [8, 8])
    expect(loadOlder).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
