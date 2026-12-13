import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import WorkspaceRepoInput from './WorkspaceRepoInput.vue'

function mountInput(repos: string[] = []) {
  const wrapper = mount(WorkspaceRepoInput, {
    props: {
      repos,
      pending: '',
      'onUpdate:repos': (value: string[]) => wrapper.setProps({ repos: value }),
      'onUpdate:pending': (value: string) => wrapper.setProps({ pending: value }),
    },
  })
  return wrapper
}

describe('WorkspaceRepoInput', () => {
  it('adds a typed repository with Add or Enter and clears the field', async () => {
    const wrapper = mountInput()
    const input = wrapper.get('input')
    await input.setValue('  https://github.com/acme/api  ')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Add')
      ?.trigger('click')
    expect(wrapper.props('repos')).toEqual(['https://github.com/acme/api'])
    expect(wrapper.props('pending')).toBe('')
    await input.setValue('https://github.com/acme/web')
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.props('repos')).toEqual([
      'https://github.com/acme/api',
      'https://github.com/acme/web',
    ])
    expect(wrapper.text()).toContain('api')
    expect(wrapper.text()).toContain('web')
  })

  it('ignores blank and duplicate entries and other keys', async () => {
    const wrapper = mountInput(['https://github.com/acme/api'])
    const input = wrapper.get('input')
    await input.setValue('https://github.com/acme/api')
    await input.trigger('keydown', { key: 'Enter' })
    expect(wrapper.props('repos')).toEqual(['https://github.com/acme/api'])
    expect(wrapper.props('pending')).toBe('https://github.com/acme/api')
    await input.setValue('https://github.com/acme/new')
    await input.trigger('keydown', { key: 'a' })
    expect(wrapper.props('repos')).toEqual(['https://github.com/acme/api'])
  })

  it('removes a repository', async () => {
    const wrapper = mountInput(['https://github.com/acme/api', 'https://github.com/acme/web'])
    await wrapper.findAll('span button')[0]?.trigger('click')
    expect(wrapper.props('repos')).toEqual(['https://github.com/acme/web'])
  })
})
