import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { SwitchRoot } from 'reka-ui'

import Switch from './Switch.vue'

enableAutoUnmount(afterEach)

describe('Switch', () => {
  it('forwards its form props and passes as/asChild through to the reka-ui root', () => {
    const wrapper = mount(Switch, {
      props: { modelValue: true, name: 'notify', size: 'sm' },
      attrs: { as: 'span' },
    })

    expect(wrapper.findComponent(SwitchRoot).props()).toMatchObject({
      modelValue: true,
      name: 'notify',
      as: 'span',
    })
    const root = wrapper.get('[data-slot="switch"]')
    expect(root.element.tagName).toBe('SPAN')
    expect(root.attributes('data-size')).toBe('sm')
  })
})
