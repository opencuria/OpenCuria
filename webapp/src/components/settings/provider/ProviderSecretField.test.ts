import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ProviderSecretField from './ProviderSecretField.vue'

function mountField(hasSavedSecret: boolean, required = false) {
  const wrapper = mount(ProviderSecretField, {
    props: {
      id: 'api-key',
      label: 'API key',
      placeholder: 'sk-…',
      hasSavedSecret,
      required,
      hint: 'Leave blank to keep the saved key',
      modelValue: '',
      'onUpdate:modelValue': (value: string) => wrapper.setProps({ modelValue: value }),
    },
  })
  return wrapper
}

describe('ProviderSecretField', () => {
  it('takes a new key as a password field', async () => {
    const wrapper = mountField(false)
    const input = wrapper.get('#api-key')
    expect(input.attributes('type')).toBe('password')
    await input.setValue('sk-123')
    expect(wrapper.props('modelValue')).toBe('sk-123')
    expect(wrapper.find('[data-testid="account-key-hint"]').exists()).toBe(false)
  })

  it('explains a saved key and stresses when it must be entered again', () => {
    const hint = mountField(true).get('[data-testid="account-key-hint"]')
    expect(hint.text()).toBe('Leave blank to keep the saved key')
    expect(hint.classes()).toContain('text-muted-foreground')
    expect(mountField(true, true).get('[data-testid="account-key-hint"]').classes()).toContain(
      'text-destructive',
    )
  })
})
