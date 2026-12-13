import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import Input from './Input.vue'

describe('Input', () => {
  it('binds its value both ways and keeps passed attributes', async () => {
    const wrapper = mount(Input, {
      props: {
        modelValue: 'start',
        class: 'font-mono',
        'onUpdate:modelValue': (value: string | number) => wrapper.setProps({ modelValue: value }),
      },
      attrs: { placeholder: 'Name', type: 'password' },
    })
    const input = wrapper.get('input')
    expect(input.element.value).toBe('start')
    expect(input.attributes('placeholder')).toBe('Name')
    expect(input.attributes('type')).toBe('password')
    expect(input.classes()).toContain('font-mono')
    await input.setValue('typed')
    expect(wrapper.props('modelValue')).toBe('typed')
    await wrapper.setProps({ modelValue: 'reset' })
    expect(input.element.value).toBe('reset')
  })

  it('starts from a default value without a bound one', () => {
    const wrapper = mount(Input, { props: { defaultValue: 'default' } })
    expect(wrapper.get('input').element.value).toBe('default')
  })
})
