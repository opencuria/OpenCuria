import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import RunnerLimitSlider from './RunnerLimitSlider.vue'

function mountSlider(disabled = false) {
  const wrapper = mount(RunnerLimitSlider, {
    props: {
      label: 'Max',
      min: 1,
      max: 16,
      step: 1,
      disabled,
      modelValue: 4,
      'onUpdate:modelValue': (value: number) => wrapper.setProps({ modelValue: value }),
    },
  })
  return wrapper
}

describe('RunnerLimitSlider', () => {
  it('keeps the slider and the number field on one value', async () => {
    const wrapper = mountSlider()
    const [range, number] = wrapper.findAll('input')
    expect(range?.attributes()).toMatchObject({ min: '1', max: '16', step: '1' })
    await range?.setValue('8')
    expect(wrapper.props('modelValue')).toBe(8)
    expect((number?.element as HTMLInputElement).value).toBe('8')
    await number?.setValue('12')
    expect(wrapper.props('modelValue')).toBe(12)
    expect((range?.element as HTMLInputElement).value).toBe('12')
    expect(wrapper.text()).toBe('Max')
  })

  it('locks both inputs while disabled', () => {
    for (const input of mountSlider(true).findAll('input')) {
      expect(input.attributes('disabled')).toBeDefined()
    }
  })
})
