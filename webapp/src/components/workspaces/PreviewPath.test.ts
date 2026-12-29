import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'
import type { VueWrapper } from '@vue/test-utils'

import PreviewPath from './PreviewPath.vue'

const wrappers: VueWrapper[] = []
afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => {
    wrapper.unmount()
  })
})

/** The focused field of a preview that shows /todos. */
function mountField() {
  const wrapper = mount(PreviewPath, {
    props: { path: '/todos', disabled: false },
    attachTo: document.body,
  })
  wrappers.push(wrapper)
  const input = wrapper.find('input')
  input.element.focus()
  return { wrapper, input }
}

describe('PreviewPath', () => {
  it.each([
    ['/login?next=%2F#form', '/login?next=%2F#form'],
    [' login ', '/login'],
    ['', '/'],
  ])('opens the typed path %j and leaves the field', async (text, path) => {
    const { wrapper, input } = mountField()
    await input.setValue(text)
    expect(wrapper.emitted('open')).toBeUndefined()
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('open')).toEqual([[path]])
    expect(document.activeElement).not.toBe(input.element)
  })

  it('opens the path again when nothing was typed', async () => {
    const { wrapper, input } = mountField()
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('open')).toEqual([['/todos']])
  })

  it('follows the preview, but keeps what is being typed', async () => {
    const { wrapper, input } = mountField()
    await wrapper.setProps({ path: '/admin/' })
    expect(input.element.value).toBe('/admin/')
    await input.setValue('/log')
    await wrapper.setProps({ path: '/elsewhere' })
    expect(input.element.value).toBe('/log')
    await input.trigger('blur')
    expect(input.element.value).toBe('/elsewhere')
  })

  it('drops what was typed on Escape', async () => {
    const { wrapper, input } = mountField()
    await input.setValue('/log')
    await input.trigger('keydown', { key: 'Escape' })
    expect(input.element.value).toBe('/todos')
    expect(document.activeElement).not.toBe(input.element)
    expect(wrapper.emitted('open')).toBeUndefined()
  })
})
