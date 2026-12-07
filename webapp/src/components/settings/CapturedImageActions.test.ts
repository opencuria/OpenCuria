import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import type { CapturedImage, ImageInstance } from '@opencuria/client/types/images'
import { buildCapturedImage, buildImageInstance } from '@opencuria/client/types/images.fixtures'

import CapturedImageActions from './CapturedImageActions.vue'

const DialogStub = {
  name: 'CreateWorkspaceFromImageInstanceDialog',
  props: ['imageInstance', 'capturedImageId', 'disabled'],
  template: '<div data-testid="new-workspace"><slot /></div>',
}

function mountActions(image: Partial<CapturedImage>, latest: ImageInstance | null) {
  return mount(CapturedImageActions, {
    props: { image: buildCapturedImage({ id: 'img-1', ...image }), latest },
    global: { stubs: { CreateWorkspaceFromImageInstanceDialog: DialogStub } },
  })
}

describe('CapturedImageActions', () => {
  it('starts a workspace from the latest ready version', () => {
    const latest = buildImageInstance({ id: 'v3' })
    const dialog = mountActions({}, latest).getComponent(DialogStub)
    expect(dialog.props()).toMatchObject({
      imageInstance: latest,
      capturedImageId: 'img-1',
      disabled: false,
    })
    const offline = mountActions({ runner_online: false }, latest)
    expect(offline.getComponent(DialogStub).props('disabled')).toBe(true)
    expect(offline.get('[data-testid="new-workspace"] button').attributes('disabled')).toBeDefined()
  })

  it('offers no new workspace without a ready version, but always delete', async () => {
    const wrapper = mountActions({}, null)
    expect(wrapper.findComponent(DialogStub).exists()).toBe(false)
    await wrapper.get('[title="Delete image"]').trigger('click')
    expect(wrapper.emitted('delete')).toHaveLength(1)
  })
})
