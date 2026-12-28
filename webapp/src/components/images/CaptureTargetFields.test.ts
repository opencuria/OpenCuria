import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { CapturedImage } from '@opencuria/client/types/images'
import type { Workspace } from '@opencuria/client/types/workspaces'
import { buildCapturedImage, buildImageInstance } from '@opencuria/client/types/images.fixtures'
import { buildWorkspace } from '@opencuria/client/types/workspaces.fixtures'
import { NEW_IMAGE } from '@opencuria/chat-core/imageVersions'

import { useImageStore } from '@/stores/images'
import CaptureTargetFields from './CaptureTargetFields.vue'

const stubs = {
  Select: { props: ['modelValue'], template: '<div><slot /></div>' },
  SelectTrigger: { template: '<div><slot /></div>' },
  SelectValue: { template: '<span />' },
  SelectContent: { template: '<div><slot /></div>' },
  SelectSeparator: { template: '<hr />' },
  SelectItem: {
    props: ['value'],
    template: '<div class="option" :data-value="value"><slot /></div>',
  },
}

const OWN = buildCapturedImage({
  id: 'own',
  name: 'node-dev',
  versions: [buildImageInstance({ version: 2 }), buildImageInstance({ version: 4 })],
})

function workspace(baseLineId: string | null = null, id = 'workspace-1'): Workspace {
  return buildWorkspace({
    id,
    runner_id: 'runner-1',
    base_image: baseLineId
      ? {
          id: 'instance',
          line_kind: 'captured',
          line_id: baseLineId,
          name: 'node-dev',
          version: 4,
          message: '',
          status: 'ready',
          latest_id: null,
          latest_version: null,
          update_available: false,
        }
      : null,
  })
}

function seedImages(images: CapturedImage[]) {
  const store = useImageStore()
  store.capturedImages = images
  return vi.spyOn(store, 'fetchCapturedImages').mockResolvedValue()
}

async function mountFields(target: Workspace | null, initial = NEW_IMAGE) {
  const wrapper = mount(CaptureTargetFields, {
    props: {
      workspace: target,
      target: initial,
      name: '',
      message: '',
      // The preselection can run while mounting, before `wrapper` exists.
      'onUpdate:target': (value: string) =>
        Promise.resolve().then(() => wrapper.setProps({ target: value })),
      'onUpdate:name': (value: string) => wrapper.setProps({ name: value }),
      'onUpdate:message': (value: string) => wrapper.setProps({ message: value }),
    },
    global: { stubs },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('CaptureTargetFields', () => {
  it('offers idle images on the same runner with their next version', async () => {
    seedImages([
      OWN,
      buildCapturedImage({ id: 'elsewhere', runner_id: 'runner-2' }),
      buildCapturedImage({ id: 'busy', versions: [buildImageInstance({ status: 'capturing' })] }),
    ])
    const wrapper = await mountFields(workspace())
    const options = wrapper.findAll('.option')
    expect(options.map((option) => option.attributes('data-value'))).toEqual([NEW_IMAGE, 'own'])
    expect(options[1]?.text()).toBe('node-dev · v5')
  })

  it('preselects the image the workspace was captured from', async () => {
    seedImages([OWN])
    const wrapper = await mountFields(workspace('own'))
    expect(wrapper.props('target')).toBe('own')
    expect(wrapper.find('[data-testid="capture-name-input"]').exists()).toBe(false)
    await wrapper.get('[data-testid="capture-message-input"]').setValue('  Added jq  ')
    expect(wrapper.vm.isValid).toBe(true)
    expect(wrapper.vm.payload()).toEqual({ captured_image_id: 'own', message: 'Added jq' })
    await wrapper.setProps({ workspace: workspace(null, 'workspace-2') })
    await flushPromises()
    expect(wrapper.props('target')).toBe(NEW_IMAGE)
  })

  it('needs a name for a new image', async () => {
    seedImages([OWN])
    const wrapper = await mountFields(workspace())
    expect(wrapper.vm.isValid).toBe(false)
    await wrapper.get('[data-testid="capture-name-input"]').setValue('  py-dev ')
    expect(wrapper.vm.isValid).toBe(true)
    expect(wrapper.vm.payload()).toEqual({ name: 'py-dev', message: '' })
    await wrapper.setProps({ target: 'gone' })
    expect(wrapper.vm.isValid).toBe(false)
  })

  it('loads the captured images once when none are known', async () => {
    const fetch = seedImages([])
    await mountFields(null)
    expect(fetch).toHaveBeenCalledOnce()
    useImageStore().capturedImages = [OWN]
    await mountFields(null)
    expect(fetch).toHaveBeenCalledOnce()
  })
})
