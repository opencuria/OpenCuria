import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

import type { AutosaveState } from '@/composables/useAutosave'
import AutosaveStatus from './AutosaveStatus.vue'

function status(overrides: Partial<AutosaveState>) {
  const state: AutosaveState = {
    saving: false,
    error: null,
    dirty: false,
    valid: true,
    flush: vi.fn(() => Promise.resolve(true)),
    ...overrides,
  }
  return { state, wrapper: mount(AutosaveStatus, { props: { state } }) }
}

describe('AutosaveStatus', () => {
  it('names the save state', () => {
    expect(status({}).wrapper.text()).toBe('All changes saved')
    const saving = status({ saving: true, error: 'x' }).wrapper
    expect(saving.get('span').text()).toBe('Saving…')
    expect(saving.get('button').attributes('disabled')).toBeDefined()
    expect(status({ dirty: true }).wrapper.text()).toBe('Waiting to save…')
    expect(status({ dirty: true, valid: false }).wrapper.text()).toBe('Check your input')
  })

  it('reports a failed save and retries it', async () => {
    const { state, wrapper } = status({ error: 'Offline', dirty: true })
    expect(wrapper.get('span').text()).toBe('Changes not saved: Offline')
    expect(wrapper.get('span').classes()).toContain('text-destructive')
    await wrapper.get('button').trigger('click')
    expect(state.flush).toHaveBeenCalledOnce()
    expect(status({}).wrapper.find('button').exists()).toBe(false)
  })
})
