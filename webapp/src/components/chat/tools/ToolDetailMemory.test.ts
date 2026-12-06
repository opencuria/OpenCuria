import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import ToolDetailMemory from './ToolDetailMemory.vue'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import { makePart } from './toolDetails.fixtures'

describe('tool detail components', () => {
  beforeEach(() => {
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)
  })

  it('renders memory citations with safe text paths and line ranges', () => {
    const wrapper = mount(ToolDetailMemory, {
      props: {
        part: makePart({
          tool: 'memory',
          input: {
            arguments:
              '{"operation":"recall","entries":[{"path":"notes/plan.md","lineStart":4,"lineEnd":8,"note":"requested"}]}',
          },
          output:
            '{"citations":[{"path":"notes/source.md","lineStart":12,"lineEnd":12,"note":"found"}]}',
        }),
      },
    })
    expect(wrapper.text()).toContain('notes/plan.md')
    expect(wrapper.text()).toContain('L4–L8')
    expect(wrapper.text()).toContain('notes/source.md')
    expect(wrapper.text()).toContain('L12')
  })
})
