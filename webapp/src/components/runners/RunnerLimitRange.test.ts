import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import RunnerLimitRange from './RunnerLimitRange.vue'
import RunnerLimitSlider from './RunnerLimitSlider.vue'

function mountRange(values = { min: 2, standard: 4, max: 8 }) {
  const wrapper = mount(RunnerLimitRange, {
    props: {
      title: 'vCPUs',
      step: 1,
      ceiling: 32,
      disabled: false,
      ...values,
      'onUpdate:min': (value: number) => wrapper.setProps({ min: value }),
      'onUpdate:standard': (value: number) => wrapper.setProps({ standard: value }),
      'onUpdate:max': (value: number) => wrapper.setProps({ max: value }),
    },
  })
  return wrapper
}

function bounds(wrapper: ReturnType<typeof mountRange>) {
  return wrapper
    .findAllComponents(RunnerLimitSlider)
    .map((slider) => [slider.props('label'), slider.props('min'), slider.props('max')])
}

describe('RunnerLimitRange', () => {
  it('keeps minimum, default and maximum inside each other', async () => {
    const wrapper = mountRange()
    expect(wrapper.text()).toContain('vCPUs')
    expect(bounds(wrapper)).toEqual([
      ['Min', 1, 8],
      ['Default', 2, 8],
      ['Max', 2, 32],
    ])
    await wrapper.findAllComponents(RunnerLimitSlider)[0]?.find('input').setValue('3')
    expect(wrapper.props('min')).toBe(3)
    expect(bounds(wrapper)[1]).toEqual(['Default', 3, 8])
  })

  it('never offers bounds below one step', () => {
    expect(bounds(mountRange({ min: 0, standard: 0, max: 0 }))).toEqual([
      ['Min', 1, 1],
      ['Default', 0, 0],
      ['Max', 1, 32],
    ])
  })
})
