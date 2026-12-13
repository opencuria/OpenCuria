import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import { selectStubs } from '@/components/ui/stubs.fixtures'
import CredentialTypeSelect from './CredentialTypeSelect.vue'

describe('CredentialTypeSelect', () => {
  it('offers the credential kinds and reports the chosen one', async () => {
    const wrapper = mount(CredentialTypeSelect, {
      props: {
        options: [
          { value: 'env', label: 'Environment variable' },
          { value: 'file', label: 'File' },
        ],
        modelValue: 'env',
        'onUpdate:modelValue': (value: string) => wrapper.setProps({ modelValue: value }),
      },
      global: { stubs: selectStubs },
    })
    expect(wrapper.findAll('.option').map((option) => option.text())).toEqual([
      'Environment variable',
      'File',
    ])
    wrapper.getComponent(selectStubs.Select).vm.$emit('update:modelValue', 'file')
    await wrapper.vm.$nextTick()
    expect(wrapper.props('modelValue')).toBe('file')
  })
})
