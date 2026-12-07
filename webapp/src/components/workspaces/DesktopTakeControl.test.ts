import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'

import DesktopTakeControl from './DesktopTakeControl.vue'

const desktop = reactive({ isConnected: true, computerUseActive: true })
vi.mock('@/stores/desktop', () => ({ useDesktopStore: () => desktop }))

beforeEach(() => {
  Object.assign(desktop, { isConnected: true, computerUseActive: true })
})

describe('DesktopTakeControl', () => {
  it('lets the user stop Computer Use on a connected desktop', async () => {
    const wrapper = mount(DesktopTakeControl, { props: { busy: false } })
    await wrapper.get('[data-testid="desktop-take-control"]').trigger('click')
    expect(wrapper.emitted('takeControl')).toHaveLength(1)
    await wrapper.setProps({ busy: true })
    expect(wrapper.get('[data-testid="desktop-take-control"]').attributes('disabled')).toBeDefined()
  })

  it('appears only while Computer Use drives a connected desktop', async () => {
    const wrapper = mount(DesktopTakeControl, { props: { busy: false } })
    desktop.computerUseActive = false
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
    desktop.computerUseActive = true
    desktop.isConnected = false
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
  })
})
