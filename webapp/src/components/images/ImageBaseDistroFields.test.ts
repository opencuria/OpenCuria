import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ImageBaseDistroFields from './ImageBaseDistroFields.vue'

const SelectStub = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div data-testid="preset" :data-value="modelValue"><slot /></div>',
}
const stubs = {
  Select: SelectStub,
  SelectTrigger: { template: '<div><slot /></div>' },
  SelectValue: { template: '<span />' },
  SelectContent: { template: '<div><slot /></div>' },
  SelectItem: {
    props: ['value'],
    template: '<div class="option" :data-value="value"><slot /></div>',
  },
}

function mountFields(preset: string, customInvalid = false) {
  const wrapper = mount(ImageBaseDistroFields, {
    props: {
      preset,
      custom: '',
      customInvalid,
      'onUpdate:preset': (value: string) => wrapper.setProps({ preset: value }),
      'onUpdate:custom': (value: string) => wrapper.setProps({ custom: value }),
    },
    global: { stubs },
  })
  return wrapper
}

describe('ImageBaseDistroFields', () => {
  it('lists the presets with readable names and Other', () => {
    const options = mountFields('ubuntu:24.04').findAll('.option')
    expect(options[0]?.attributes('data-value')).toBe('ubuntu:22.04')
    expect(options.map((option) => option.text())).toContain('Windows 11 Pro')
    expect(options[options.length - 1]?.text()).toBe('Other…')
  })

  it('asks for an Ubuntu version only for Other', async () => {
    const wrapper = mountFields('ubuntu:24.04')
    expect(wrapper.find('#image-definition-custom-base').exists()).toBe(false)
    wrapper.getComponent(SelectStub).vm.$emit('update:modelValue', 'custom')
    await wrapper.vm.$nextTick()
    await wrapper.get('#image-definition-custom-base').setValue('ubuntu:25.04')
    expect(wrapper.props('custom')).toBe('ubuntu:25.04')
    expect(wrapper.text()).not.toContain('Use ubuntu:<version>.')
  })

  it('flags an invalid custom version', () => {
    const wrapper = mountFields('custom', true)
    expect(wrapper.text()).toContain('Use ubuntu:<version>.')
    expect(wrapper.get('#image-definition-custom-base').attributes('aria-invalid')).toBe('true')
  })
})
