import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import SidePanelToggle from './SidePanelToggle.vue'

describe('SidePanelToggle', () => {
  it('names the action the click takes and emits toggle', async () => {
    const wrapper = mount(SidePanelToggle, { props: { open: false } })
    const button = wrapper.get('[data-testid="workspace-chat-header-toggle-side-panel"]')
    expect(button.attributes('title')).toBe('Open side panel')
    await button.trigger('click')
    expect(wrapper.emitted('toggle')).toHaveLength(1)
    await wrapper.setProps({ open: true })
    expect(button.attributes('title')).toBe('Close side panel')
    expect(button.find('svg').classes()).toContain('text-primary')
  })

  it('does nothing while disabled', async () => {
    const wrapper = mount(SidePanelToggle, { props: { open: false, disabled: true } })
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('toggle')).toBeUndefined()
  })
})
