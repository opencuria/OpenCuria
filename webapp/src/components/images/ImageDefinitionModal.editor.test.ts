import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ImageDefinitionModal from './ImageDefinitionModal.vue'
import { updateImageDefinition } from '@/services/workspaces.api'
import type { ImageDefinition } from '@opencuria/client/types/images'
import { buildImageDefinition } from '@opencuria/client/types/images.fixtures'

vi.mock('@/services/workspaces.api', () => ({
  updateImageDefinition: vi.fn(),
  createImageDefinition: vi.fn(),
  listImageDefinitions: vi.fn(() => Promise.resolve([])),
  listRunnerImageBuilds: vi.fn(() => Promise.resolve([])),
}))
vi.mock('@/services/api', async () => ({
  ...(await vi.importActual<typeof import('@/services/api')>('@/services/api')),
  get: vi.fn(() => Promise.resolve([])),
}))
vi.mock('vue-sonner', () => ({ toast: { error: vi.fn() } }))

const dialogStubs = Object.fromEntries(
  [
    'DialogContent',
    'DialogHeader',
    'DialogTitle',
    'DialogDescription',
    'DialogBody',
    'DialogFooter',
  ].map((name) => [name, { template: '<div><slot /></div>' }]),
)
const global = {
  stubs: {
    ...dialogStubs,
    Dialog: { props: ['open'], template: '<div v-if="open"><slot /></div>' },
  },
}
const definition: ImageDefinition = buildImageDefinition({
  id: 'image-1',
  organization_id: 'org-1',
  name: 'Dev',
  base_distro: 'ubuntu:22.04',
  created_at: '',
  updated_at: '',
})

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers()
  vi.clearAllMocks()
  vi.mocked(updateImageDefinition).mockResolvedValue(definition)
})

describe('image definition editor', () => {
  it('opens Advanced for recipes that use it and rejects non-Ubuntu bases', async () => {
    const wrapper = mount(ImageDefinitionModal, {
      props: {
        open: true,
        imageDefinition: { ...definition, base_distro: 'debian:12', env_vars: { LANG: 'C' } },
      },
      global,
    })
    expect((wrapper.get('#image-definition-env').element as HTMLTextAreaElement).value).toBe(
      'LANG=C',
    )
    expect(wrapper.text()).toContain('Use ubuntu:<version>.')
    await wrapper.get('#image-definition-form').trigger('submit')
    expect(wrapper.emitted('saved')).toBeUndefined()

    await wrapper.get('#image-definition-custom-base').setValue('ubuntu:25.04')
    await wrapper.get('#image-definition-form').trigger('submit')
    expect(wrapper.emitted('saved')).toEqual([
      [expect.objectContaining({ base_distro: 'ubuntu:25.04', env_vars: { LANG: 'C' } })],
    ])
  })
})
