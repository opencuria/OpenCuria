import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import { FakeResizeObserver } from '@/components/observers.fixtures'
import { present } from '@/components/queries.fixtures'
import type { HarnessMessage } from '@opencuria/chat-core/harness'
import HarnessChatContainer from './HarnessChatContainer.vue'

const VIEWPORT = 500

/** Lets a test report the height a row grew to. */
class RowObserver extends FakeResizeObserver {
  static last: RowObserver | null = null
  constructor(private readonly callback: ResizeObserverCallback) {
    super()
    RowObserver.last = this
  }
  report(target: Element, height: number): void {
    const entry: ResizeObserverEntry = {
      target,
      contentRect: new DOMRectReadOnly(0, 0, 0, height),
      contentBoxSize: [],
      borderBoxSize: [],
      devicePixelContentBoxSize: [],
    }
    this.callback([entry], this)
  }
}

function answer(): HarnessMessage {
  return { id: 'answer', session_id: 'session-1', role: 'assistant', content: 'Hi', parts: [] }
}

async function mountTranscript() {
  const wrapper = mount(HarnessChatContainer, {
    props: { messages: [answer()] },
    global: {
      stubs: { HarnessMessageView: { template: '<div />' } },
    },
  })
  await flushPromises()
  const row = wrapper.get('[data-message-id]').element
  const scroller = present(row.closest('.overflow-y-auto'))
  const layout = { height: 1000, top: 500 }
  Object.defineProperties(scroller, {
    clientHeight: { get: () => VIEWPORT },
    scrollHeight: { get: () => layout.height },
    scrollTop: {
      get: () => layout.top,
      set: (top: number) => {
        layout.top = Math.min(top, layout.height - VIEWPORT)
      },
    },
  })
  scroller.dispatchEvent(new Event('scroll'))

  function grow(by: number): void {
    layout.height += by
  }
  async function resized(): Promise<void> {
    RowObserver.last?.report(row, layout.height)
    await flushPromises()
  }
  function scroll(top?: number): void {
    if (top !== undefined) layout.top = top
    scroller.dispatchEvent(new Event('scroll'))
  }
  return { wrapper, layout, grow, resized, scroll }
}

describe('HarnessChatContainer tail', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', RowObserver)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('follows an answer that grows while it streams', async () => {
    const { wrapper, layout, grow, resized } = await mountTranscript()
    grow(40)
    await resized()
    expect(layout.top).toBe(540)
    wrapper.unmount()
  })

  it('keeps following when the answer grew far before a scroll event arrives', async () => {
    const { wrapper, layout, grow, resized, scroll } = await mountTranscript()
    grow(300)
    scroll()
    await resized()
    expect(layout.top).toBe(800)
    wrapper.unmount()
  })

  it('keeps following when rows shrink to their measured height and the answer grows', async () => {
    const { wrapper, layout, grow, resized, scroll } = await mountTranscript()
    grow(3000)
    await resized()
    expect(layout.top).toBe(3500)
    grow(-3200)
    await resized()
    grow(300)
    scroll()
    await resized()
    expect(layout.top).toBe(600)
    wrapper.unmount()
  })

  it('stays where the reader scrolled up to', async () => {
    const { wrapper, layout, grow, resized, scroll } = await mountTranscript()
    scroll(300)
    grow(200)
    await resized()
    expect(layout.top).toBe(300)
    wrapper.unmount()
  })

  it('follows again once the reader is back at the end', async () => {
    const { wrapper, layout, grow, resized, scroll } = await mountTranscript()
    scroll(100)
    scroll(500)
    grow(50)
    await resized()
    expect(layout.top).toBe(550)
    wrapper.unmount()
  })
})
