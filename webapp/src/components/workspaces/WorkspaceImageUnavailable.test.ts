import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import WorkspaceImageUnavailable from './WorkspaceImageUnavailable.vue'

function mountState(props: {
  reason: 'error' | 'empty'
  admin?: boolean
  setupTab?: 'runners' | 'images'
  error?: string | null
}) {
  return mount(WorkspaceImageUnavailable, {
    props: { error: null, admin: false, setupTab: 'images', ...props },
  })
}

describe('WorkspaceImageUnavailable', () => {
  it('offers a retry when the image check failed', async () => {
    const wrapper = mountState({ reason: 'error', error: 'Network down' })
    const state = wrapper.get('[data-testid="create-workspace-image-error"]')
    expect(state.text()).toContain('Network down')
    await state.get('button').trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)
  })

  it('sends admins to the next setup step', async () => {
    const runners = mountState({ reason: 'empty', admin: true, setupTab: 'runners' })
    expect(runners.text()).toContain('Connect a runner first.')
    const setup = runners.get('[data-testid="create-workspace-image-setup"]')
    expect(setup.text()).toBe('Open runners')
    await setup.trigger('click')
    expect(runners.emitted('setup')).toHaveLength(1)
    const images = mountState({ reason: 'empty', admin: true })
    expect(images.text()).toContain('Build one on your runner first.')
    expect(images.get('[data-testid="create-workspace-image-setup"]').text()).toBe(
      'Open image definitions',
    )
  })

  it('tells members to wait without setup actions', () => {
    const wrapper = mountState({ reason: 'empty', setupTab: 'runners' })
    expect(wrapper.text()).toContain('You can create one as soon as an image is ready.')
    expect(wrapper.find('[data-testid="create-workspace-image-setup"]').exists()).toBe(false)
  })
})
