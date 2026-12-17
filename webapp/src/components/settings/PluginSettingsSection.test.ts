import { describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

import PluginSettingsSection from './PluginSettingsSection.vue'
import type { PluginSettingForm } from '@opencuria/chat-core/pluginForms'

describe('PluginSettingsSection', () => {
  it('adds an open setting, shows its errors and removes it', async () => {
    const wrapper = mount(PluginSettingsSection, {
      props: {
        modelValue: [],
        expanded: [],
        errors: ['Setting #1: add the choices.'],
        'onUpdate:modelValue': (value: PluginSettingForm[]) => {
          void wrapper.setProps({ modelValue: value })
        },
        'onUpdate:expanded': (value: string[]) => {
          void wrapper.setProps({ expanded: value })
        },
      },
    })

    await wrapper.get('[data-testid="plugin-add-setting"]').trigger('click')
    await flushPromises()
    const [setting] = wrapper.props('modelValue')
    expect(wrapper.props('expanded')).toEqual([setting?.uid])
    expect(wrapper.text()).toContain('Add the choices.')
    await wrapper.get('[data-testid="plugin-setting-key-0"]').setValue('region')
    expect(wrapper.props('modelValue')[0]?.key).toBe('region')
    await wrapper.get('[data-testid="plugin-remove-setting-0"]').trigger('click')
    expect(wrapper.props('modelValue')).toEqual([])
  })
})
