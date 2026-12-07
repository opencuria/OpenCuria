import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { reactive } from 'vue'

import DesktopConnectionDot from './DesktopConnectionDot.vue'

const desktop = reactive({ isConnected: false, isConnecting: false, computerUseActive: false })
vi.mock('@/stores/desktop', () => ({ useDesktopStore: () => desktop }))

beforeEach(() => {
  Object.assign(desktop, { isConnected: false, isConnecting: false })
})

describe('DesktopConnectionDot', () => {
  it('is green when connected, pulses while connecting and hides otherwise', async () => {
    const wrapper = mount(DesktopConnectionDot)
    expect(wrapper.find('span').exists()).toBe(false)
    desktop.isConnecting = true
    await wrapper.vm.$nextTick()
    expect(wrapper.get('span').attributes('title')).toBe('Connecting…')
    expect(wrapper.get('span').classes()).toContain('animate-pulse')
    desktop.isConnected = true
    await wrapper.vm.$nextTick()
    expect(wrapper.get('span').attributes('title')).toBe('Connected')
    expect(wrapper.get('span').classes()).toContain('bg-success')
  })
})
