import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { WindowsProductKey } from '@opencuria/client/types/windowsLicensing'

import { tooltipStubs } from '@/components/ui/stubs.fixtures'
import WindowsProductKeyRow from './WindowsProductKeyRow.vue'
import { productKey } from './windowsKeys.fixtures'

function mountRow(overrides: Partial<WindowsProductKey> = {}) {
  return mount(WindowsProductKeyRow, {
    props: { productKey: productKey(overrides) },
    global: { stubs: tooltipStubs },
  })
}

describe('WindowsProductKeyRow', () => {
  it('names the key by its label and suffix and counts its seats', () => {
    const wrapper = mountRow({ used_seats: 1 })
    expect(wrapper.text()).toContain('Volume license')
    expect(wrapper.text()).toContain('…ABCDE')
    expect(wrapper.text()).toContain('1/3')
    expect(mountRow({ label: '' }).text()).toContain('Product key')
  })

  it('edits any key and deletes only an unused one', async () => {
    const unused = mountRow()
    await unused.get('[data-testid="windows-key-edit-key-1"]').trigger('click')
    await unused.get('[data-testid="windows-key-delete-key-1"]').trigger('click')
    expect(unused.emitted('edit')).toHaveLength(1)
    expect(unused.emitted('delete')).toEqual([[unused.props('productKey')]])
    const used = mountRow({ used_seats: 2 })
    expect(
      used.get('[data-testid="windows-key-delete-key-1"]').attributes('disabled'),
    ).toBeDefined()
    expect(used.text()).toContain('In use by 2 workspaces')
    expect(mountRow({ used_seats: 1 }).text()).toContain('In use by 1 workspace')
  })

  it('lists who holds its seats with their activation state', async () => {
    const wrapper = mountRow({
      used_seats: 1,
      assignments: [{ owner_label: 'Ada', activation_status: 'activated' }],
    })
    const toggle = wrapper.get('[data-testid="windows-key-assignments-key-1"]')
    expect(toggle.text()).toContain('1 assigned')
    await toggle.trigger('click')
    expect(wrapper.text()).toContain('Ada')
    expect(wrapper.text()).toContain('Activated')
    expect(mountRow().find('[data-testid="windows-key-assignments-key-1"]').exists()).toBe(false)
  })
})
