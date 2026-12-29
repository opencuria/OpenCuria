import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginSettingEditor from './PluginSettingEditor.vue'
import { emptySettingForm, type PluginSettingForm } from '@opencuria/chat-core/pluginForms'

function mountEditor(setting: PluginSettingForm = { ...emptySettingForm(), uid: 'u1' }) {
  const wrapper = mount(PluginSettingEditor, {
    props: {
      modelValue: setting,
      open: true,
      index: 0,
      errors: [],
      'onUpdate:modelValue': (value: PluginSettingForm) => {
        void wrapper.setProps({ modelValue: value })
      },
    },
  })
  return wrapper
}

describe('PluginSettingEditor', () => {
  it('edits label, key, default and description and shows the placeholder', async () => {
    const wrapper = mountEditor()

    await wrapper.get('#setting-label-u1').setValue('Region')
    await wrapper.get('[data-testid="plugin-setting-key-0"]').setValue(' Region ')
    await wrapper.get('#setting-default-u1').setValue('eu')
    await wrapper.get('#setting-description-u1').setValue('Data region')

    const value = wrapper.props('modelValue')
    expect(value).toMatchObject({
      label: 'Region',
      key: 'region',
      defaultValue: 'eu',
      description: 'Data region',
    })
    expect(wrapper.find('#setting-options-u1').exists()).toBe(false)
    await wrapper.setProps({ open: false })
    expect(wrapper.text()).toContain('{{setting.region}}')
  })

  it('lists the choices of a select setting and can be removed', async () => {
    const wrapper = mountEditor({ ...emptySettingForm(), uid: 'u1', type: 'select' })

    await wrapper.get('#setting-options-u1').setValue('eu, us')

    expect(wrapper.props('modelValue').options).toEqual(['eu', 'us'])
    await wrapper.get('[data-testid="plugin-remove-setting-0"]').trigger('click')
    expect(wrapper.emitted('remove')).toHaveLength(1)
  })
})
