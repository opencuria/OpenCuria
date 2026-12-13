import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import QemuResourceSlider from './QemuResourceSlider.vue'

describe('QemuResourceSlider', () => {
  it('keeps slider and number field on one value within the runner bounds', async () => {
    const wrapper = mount(QemuResourceSlider, {
      props: {
        label: 'Memory (MB)',
        min: 1024,
        max: 16384,
        step: 512,
        modelValue: 4096,
        'onUpdate:modelValue': (value: number) => wrapper.setProps({ modelValue: value }),
      },
    })
    const [range, number] = wrapper.findAll('input')
    expect(range?.attributes()).toMatchObject({ min: '1024', max: '16384', step: '512' })
    expect(wrapper.text()).toContain('Memory (MB)')
    expect(wrapper.text()).toContain('1024')
    expect(wrapper.text()).toContain('16384')
    await range?.setValue('8192')
    expect(wrapper.props('modelValue')).toBe(8192)
    expect((number?.element as HTMLInputElement).value).toBe('8192')
    await number?.setValue('2048')
    expect(wrapper.props('modelValue')).toBe(2048)
  })
})
