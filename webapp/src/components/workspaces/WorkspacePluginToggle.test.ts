import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { makePlugin } from '@/components/settings/PluginEditorDialog.fixtures'
import WorkspacePluginToggle from './WorkspacePluginToggle.vue'

interface ToggleProps {
  enabled?: boolean
  available?: boolean
  needsCredential?: boolean
  detail?: string
  disabled?: boolean
}

function mountToggle(props: ToggleProps = {}) {
  return mount(WorkspacePluginToggle, {
    props: {
      plugin: makePlugin({ name: 'GitHub tools' }),
      enabled: false,
      available: true,
      needsCredential: false,
      detail: '2 skills',
      disabled: false,
      ...props,
    },
  })
}

describe('WorkspacePluginToggle', () => {
  it('toggles the plugin and shows its state', async () => {
    const wrapper = mountToggle()
    const button = wrapper.get('button')
    expect(button.attributes('aria-pressed')).toBe('false')
    expect(wrapper.text()).toContain('2 skills')
    await button.trigger('click')
    expect(wrapper.emitted('toggle')).toHaveLength(1)
    expect(mountToggle({ enabled: true }).get('button').attributes('aria-pressed')).toBe('true')
  })

  it('flags an unavailable plugin before a missing credential', () => {
    expect(
      mountToggle({ available: false, enabled: true, needsCredential: true }).text(),
    ).toContain('Unavailable · remove to save')
    const missing = mountToggle({ enabled: true, needsCredential: true })
    expect(missing.text()).toContain('Needs a credential')
    expect(missing.text()).not.toContain('2 skills')
    expect(mountToggle({ needsCredential: true }).text()).not.toContain('Needs a credential')
  })

  it('cannot be toggled while disabled', () => {
    expect(mountToggle({ disabled: true }).get('button').attributes('disabled')).toBeDefined()
  })
})
