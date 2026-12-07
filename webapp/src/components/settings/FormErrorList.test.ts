import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import FormErrorList from './FormErrorList.vue'

describe('FormErrorList', () => {
  it('lists each message and renders nothing without messages', () => {
    const wrapper = mount(FormErrorList, { props: { errors: ['Name required', 'URL invalid'] } })
    expect(wrapper.findAll('li').map((item) => item.text())).toEqual([
      'Name required',
      'URL invalid',
    ])
    expect(
      mount(FormErrorList, { props: { errors: [] } })
        .find('ul')
        .exists(),
    ).toBe(false)
  })
})
