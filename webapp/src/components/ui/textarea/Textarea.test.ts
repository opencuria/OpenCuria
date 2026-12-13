import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import Textarea from './Textarea.vue'

describe('Textarea', () => {
  it('binds its value both ways', async () => {
    const wrapper = mount(Textarea, {
      props: {
        modelValue: 'line',
        class: 'min-h-24',
        'onUpdate:modelValue': (value: string | number) => wrapper.setProps({ modelValue: value }),
      },
      attrs: { rows: 3 },
    })
    const textarea = wrapper.get('textarea')
    expect(textarea.element.value).toBe('line')
    expect(textarea.attributes('rows')).toBe('3')
    expect(textarea.classes()).toContain('min-h-24')
    await textarea.setValue('two\nlines')
    expect(wrapper.props('modelValue')).toBe('two\nlines')
  })

  it('starts from a default value without a bound one', () => {
    expect(
      mount(Textarea, { props: { defaultValue: 'draft' } }).get('textarea').element.value,
    ).toBe('draft')
  })
})
