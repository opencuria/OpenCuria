import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginSetupEditor from './PluginSetupEditor.vue'
import { emptySetupForm, type PluginSetupForm } from '@opencuria/chat-core/pluginForms'

describe('PluginSetupEditor', () => {
  it('edits both scripts and the time limit in minutes', async () => {
    const wrapper = mount(PluginSetupEditor, {
      props: {
        modelValue: emptySetupForm(),
        open: true,
        'onUpdate:modelValue': (value: PluginSetupForm) => {
          void wrapper.setProps({ modelValue: value })
        },
      },
    })

    await wrapper.get('[data-testid="plugin-setup-linux"]').setValue('apt-get install -y jq')
    await wrapper.get('[data-testid="plugin-setup-windows"]').setValue('winget install jq')
    await wrapper.get('[data-testid="plugin-setup-timeout"]').setValue('20')
    await wrapper.get('[data-testid="plugin-setup-timeout"]').setValue('0')

    expect(wrapper.props('modelValue')).toEqual({
      linux: 'apt-get install -y jq',
      windows: 'winget install jq',
      timeoutSeconds: 1200,
    })
  })
})
