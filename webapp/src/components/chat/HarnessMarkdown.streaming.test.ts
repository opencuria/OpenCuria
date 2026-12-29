import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import { sanitizeMarkdownHtml } from '@/lib/markdownHtml'
import HarnessMarkdown from './HarnessMarkdown.vue'

vi.mock('@/lib/markdownHtml', { spy: true })

type Markdown = VueWrapper<InstanceType<typeof HarnessMarkdown>>

function mountStreaming(text: string): Markdown {
  return mount(HarnessMarkdown, { props: { text, streaming: true } })
}

/** The next deltas arrive and the coalesced render runs. */
async function streamTo(wrapper: Markdown, text: string): Promise<void> {
  await wrapper.setProps({ text })
  vi.advanceTimersByTime(50)
  await nextTick()
}

describe('HarnessMarkdown streaming', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('keeps the elements of finished blocks while the answer grows and ends', async () => {
    const wrapper = mountStreaming('First\n\n- one')
    const paragraph = wrapper.get('p').element
    const list = wrapper.get('ul').element
    await streamTo(wrapper, 'First\n\n- one\n- two\n\nLast **words**')
    expect(wrapper.get('p').element).toBe(paragraph)
    expect(wrapper.get('ul').element).toBe(list)
    expect(wrapper.findAll('li').map((item) => item.text())).toEqual(['one', 'two'])

    await wrapper.setProps({
      text: 'First\n\n- one\n- two\n\nLast **words** here',
      streaming: false,
    })
    expect(wrapper.get('p').element).toBe(paragraph)
    expect(wrapper.text()).toContain('Last words here')
  })

  it('sanitizes only the block that grew', async () => {
    const wrapper = mountStreaming('First\n\nSecond')
    vi.mocked(sanitizeMarkdownHtml).mockClear()
    await streamTo(wrapper, 'First\n\nSecond grows')
    expect(vi.mocked(sanitizeMarkdownHtml).mock.calls).toEqual([['<p>Second grows</p>\n']])
    expect(wrapper.findAll('p').map((block) => block.text())).toEqual(['First', 'Second grows'])
  })

  it('links an earlier block once its reference arrives', async () => {
    const wrapper = mountStreaming('See [docs].\n\nMore')
    expect(wrapper.find('a').exists()).toBe(false)
    await streamTo(wrapper, 'See [docs].\n\nMore\n\n[docs]: https://docs.test/')
    expect(wrapper.get('a').attributes('href')).toBe('https://docs.test/')
  })

  it('keeps raw HTML that spans blocks in its element', async () => {
    const wrapper = mountStreaming('Intro')
    await streamTo(wrapper, 'Intro\n\n<blockquote>\n\nInside\n\n</blockquote>\n\nOutside')
    expect(wrapper.get('blockquote').text()).toBe('Inside')
  })
})
