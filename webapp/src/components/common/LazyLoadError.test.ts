import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import LazyLoadError from './LazyLoadError.vue'

describe('LazyLoadError', () => {
  it.for([
    [
      'code that did not load',
      new TypeError('Importing a module script failed.'),
      'Its code did not load. Check your connection and reload.',
    ],
    ['another failure', new Error('boom'), 'Reload the page to try again.'],
    ['a thrown message', 'Importing a module script failed.', 'Reload the page to try again.'],
  ] as const)('explains %s', ([, error, description]) => {
    const wrapper = mount(LazyLoadError, { props: { error } })

    expect(wrapper.text()).toContain('Could not load this view')
    expect(wrapper.text()).toContain(description)
  })

  it('leaves the reload to its host when the user clicks Reload', async () => {
    const wrapper = mount(LazyLoadError, { props: { error: new Error('boom') } })

    await wrapper.get('[data-testid="lazy-load-reload"]').trigger('click')

    expect(wrapper.emitted('reload')).toEqual([[]])
  })
})
