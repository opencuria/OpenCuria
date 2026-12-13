import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { GitFileStatus } from '@opencuria/chat-core/gitTypes'

import { copyToClipboard } from '@/stores/clipboard'
import GitFileRow from './GitFileRow.vue'

vi.mock('@/stores/clipboard', () => ({ copyToClipboard: vi.fn(() => Promise.resolve(true)) }))

function mountRow(props: { path?: string; status?: GitFileStatus; copyable?: boolean } = {}) {
  return mount(GitFileRow, {
    props: { path: 'src/lib/a.ts', status: 'M', selected: false, ...props },
    slots: { default: '<button data-testid="action">Stage</button>' },
  })
}

describe('GitFileRow', () => {
  it('shows the file name with its folder, the actions and the status', () => {
    const wrapper = mountRow({ status: 'A' })
    const name = wrapper.get('span.flex-1')
    expect(name.text()).toBe('a.ts src/lib')
    expect(wrapper.find('[data-testid="action"]').exists()).toBe(true)
    const status = wrapper.get('span.w-3')
    expect(status.text()).toBe('A')
    expect(status.attributes('title')).toBe('Added')
    expect(status.classes()).toContain('text-success')
    expect(mountRow({ path: 'README.md' }).get('span.flex-1').text()).toBe('README.md')
  })

  it('copies the full path on double click only when copyable', async () => {
    const plain = mountRow()
    expect(plain.get('span.flex-1').attributes('title')).toBeUndefined()
    await plain.get('span.flex-1').trigger('dblclick')
    expect(copyToClipboard).not.toHaveBeenCalled()

    const copyable = mountRow({ copyable: true })
    expect(copyable.get('span.flex-1').attributes('title')).toBe('src/lib/a.ts')
    await copyable.get('span.flex-1').trigger('dblclick')
    expect(copyToClipboard).toHaveBeenCalledWith('src/lib/a.ts', 'file path')
  })

  it('marks the selected row and lets the caller name the status', () => {
    const wrapper = mount(GitFileRow, {
      props: { path: 'a.ts', status: 'D', selected: true, statusTitle: 'Removed in commit' },
    })
    expect(wrapper.classes()).toContain('bg-muted')
    expect(wrapper.get('span.w-3').attributes('title')).toBe('Removed in commit')
  })
})
