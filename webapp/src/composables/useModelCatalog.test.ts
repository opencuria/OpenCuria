import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import { buildProviderModel } from '@opencuria/chat-core/harnessModels.fixtures'
import { loadProviderModelsCached } from '@/services/providerCatalog'
import { useModelCatalog } from './useModelCatalog'

vi.mock('@/services/providerCatalog', () => ({ loadProviderModelsCached: vi.fn() }))
const loadModels = vi.mocked(loadProviderModelsCached)

function host(given?: ProviderModel[]) {
  return defineComponent({
    setup() {
      return { models: useModelCatalog(() => given) }
    },
    template: '<div />',
  })
}

describe('useModelCatalog', () => {
  beforeEach(() => {
    loadModels.mockReset()
  })

  it('uses the models the parent passes without loading the catalog', () => {
    const given = [buildProviderModel({ id: 'given' })]
    const wrapper = mount(host(given))
    expect(wrapper.vm.models).toEqual(given)
    expect(loadModels).not.toHaveBeenCalled()
  })

  it('loads the cached catalog on mount', async () => {
    const catalog = [buildProviderModel({ id: 'catalog' })]
    loadModels.mockResolvedValue(catalog)
    const wrapper = mount(host())
    await flushPromises()
    expect(wrapper.vm.models).toEqual(catalog)
  })

  it('stays empty when the catalog cannot be loaded', async () => {
    loadModels.mockRejectedValue(new Error('offline'))
    const wrapper = mount(host())
    await flushPromises()
    expect(wrapper.vm.models).toEqual([])
  })
})
