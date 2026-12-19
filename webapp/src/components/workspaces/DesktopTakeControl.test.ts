import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'

import DesktopTakeControl from './DesktopTakeControl.vue'

const desktop = reactive({
  isConnected: true,
  computerUseActive: true,
  controlRequested: false,
  ownControl: false,
})
vi.mock('@/stores/desktop', () => ({ useDesktopStore: () => desktop }))

beforeEach(() => {
  Object.assign(desktop, {
    isConnected: true,
    computerUseActive: true,
    controlRequested: false,
    ownControl: false,
  })
})

describe('DesktopTakeControl', () => {
  it('lets the user take control from a driving agent', async () => {
    const wrapper = mount(DesktopTakeControl, { props: { busy: false } })
    await wrapper.get('[data-testid="desktop-take-control"]').trigger('click')
    expect(wrapper.emitted('takeControl')).toHaveLength(1)
    await wrapper.setProps({ busy: true })
    expect(wrapper.get('[data-testid="desktop-take-control"]').attributes('disabled')).toBeDefined()
  })

  it('offers control when an agent asks for it, and giving it back once held', async () => {
    desktop.computerUseActive = false
    desktop.controlRequested = true
    const wrapper = mount(DesktopTakeControl, { props: { busy: false } })
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(true)
    desktop.ownControl = true
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
    await wrapper.get('[data-testid="desktop-release-control"]').trigger('click')
    expect(wrapper.emitted('releaseControl')).toHaveLength(1)
  })

  it('appears only while an agent drives or asks on a connected desktop', async () => {
    const wrapper = mount(DesktopTakeControl, { props: { busy: false } })
    desktop.computerUseActive = false
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
    desktop.computerUseActive = true
    desktop.isConnected = false
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
    desktop.ownControl = true
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="desktop-release-control"]').exists()).toBe(false)
  })
})
