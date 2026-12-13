import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ComposerStopButton from './ComposerStopButton.vue'

function mountStop(props: { canStop: boolean; stopping?: boolean; ghost?: boolean }) {
  return mount(ComposerStopButton, { props })
}

describe('ComposerStopButton', () => {
  it('stops the run when it can', async () => {
    const wrapper = mountStop({ canStop: true })
    const button = wrapper.get('[data-testid="composer-stop"]')
    expect(button.attributes('title')).toBe('Stop current run')
    expect(button.classes()).toContain('bg-primary')
    await button.trigger('click')
    expect(wrapper.emitted('stop')).toHaveLength(1)
  })

  it('shows progress while stopping and is inert when it cannot stop', async () => {
    const wrapper = mountStop({ canStop: false, stopping: true })
    const button = wrapper.get('[data-testid="composer-stop"]')
    expect(button.attributes('title')).toBe('Stopping…')
    expect(button.attributes('aria-busy')).toBe('true')
    expect(button.find('.animate-spin').exists()).toBe(true)
    expect(button.classes()).toContain('bg-muted')
    await button.trigger('click')
    expect(wrapper.emitted('stop')).toBeUndefined()
  })

  it('uses the quiet ghost look beside Send', () => {
    const button = mountStop({ canStop: true, ghost: true }).get('[data-testid="composer-stop"]')
    expect(button.classes()).toContain('text-muted-foreground')
    expect(button.classes()).not.toContain('bg-primary')
  })
})
