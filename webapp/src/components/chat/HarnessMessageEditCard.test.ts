import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import type { HarnessSession } from '@opencuria/chat-core/harness'
import { buildHarnessSession } from '@opencuria/chat-core/harness.fixtures'
import { buildProviderModel } from '@opencuria/chat-core/harnessModels.fixtures'

import { loadEngineModelsCached } from '@/services/providerCatalog'
import { loadRecentModels, useRecentModels } from '@/services/recentModels'
import { useHarnessStore } from '@/stores/harness'
import { dialogStubs } from '@/components/ui/stubs.fixtures'
import HarnessMessageEditCard from './HarnessMessageEditCard.vue'

vi.mock('@/services/providerCatalog', () => ({ loadEngineModelsCached: vi.fn() }))
vi.mock('@/services/recentModels', async () => {
  const { ref } = await import('vue')
  const entries = ref([{ id: 'acme/think', effort: 'high' }])
  return {
    loadRecentModels: vi.fn(() => Promise.resolve(entries.value)),
    useRecentModels: () => ({ entries }),
    recentCatalogModels: (models: { id: string }[]) =>
      models.filter((model) => entries.value.some((entry) => entry.id === model.id)),
  }
})

const MODELS = [
  buildProviderModel({ id: 'acme/think', provider: 'acme', reasoning_efforts: ['low', 'high'] }),
  buildProviderModel({ id: 'other/fast', provider: 'other' }),
]

const ModelPickerStub = {
  name: 'ModelPicker',
  props: ['model', 'effort', 'models', 'recent', 'loading'],
  emits: ['update:model', 'update:effort'],
  template: '<div data-testid="picker" />',
}

function mountCard(session: Partial<HarnessSession> = {}, busy = false) {
  useHarnessStore().sessions = [
    buildHarnessSession({ id: 's1', model: 'acme/think', reasoning_effort: 'low', ...session }),
  ]
  return mount(HarnessMessageEditCard, {
    props: { text: '  Fix the tests  ', sessionId: 's1', busy },
    global: { stubs: { ...dialogStubs, ModelPicker: ModelPickerStub } },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(loadEngineModelsCached).mockReset()
  vi.mocked(loadEngineModelsCached).mockResolvedValue(MODELS)
  vi.mocked(loadRecentModels).mockClear()
})

describe('HarnessMessageEditCard', () => {
  it('starts from the session binding and reruns with the chosen model', async () => {
    const wrapper = mountCard()
    const picker = wrapper.getComponent(ModelPickerStub)
    expect(picker.props('loading')).toBe(true)
    await flushPromises()
    expect(loadEngineModelsCached).toHaveBeenCalledWith('native')
    expect(picker.props()).toMatchObject({ model: 'acme/think', effort: 'low', loading: false })
    expect(picker.props('models')).toEqual(MODELS)
    expect(picker.props('recent')).toEqual({
      models: [MODELS[0]],
      efforts: useRecentModels().entries.value,
    })
    picker.vm.$emit('update:model', 'other/fast')
    picker.vm.$emit('update:effort', '')
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([
      ['Fix the tests', { model: 'other/fast', effort: '' }],
    ])
  })

  it('offers only the bound provider to Codex and no recents to Claude', async () => {
    const codex = mountCard({ harness_id: 'codex', model: 'other/fast' })
    await flushPromises()
    expect(codex.getComponent(ModelPickerStub).props('models')).toEqual([MODELS[1]])

    const claude = mountCard({ harness_id: 'claude' })
    await flushPromises()
    expect(loadEngineModelsCached).toHaveBeenLastCalledWith('claude')
    expect(loadRecentModels).toHaveBeenCalledTimes(1)
    expect(claude.getComponent(ModelPickerStub).props('recent')).toEqual({
      models: [],
      efforts: [],
    })
  })

  it('stops loading with an empty catalog when the models cannot be read', async () => {
    vi.mocked(loadEngineModelsCached).mockRejectedValueOnce(new Error('offline'))
    const wrapper = mountCard()
    await flushPromises()
    expect(wrapper.getComponent(ModelPickerStub).props()).toMatchObject({
      models: [],
      loading: false,
    })
  })

  it('cancels from the button or Escape', async () => {
    const wrapper = mountCard()
    await wrapper.get('[data-testid="message-edit-cancel"]').trigger('click')
    await wrapper.get('[data-testid="message-edit-input"]').trigger('keydown', { key: 'Escape' })
    expect(wrapper.emitted('cancel')).toHaveLength(2)
    expect(wrapper.emitted('submit')).toBeUndefined()
  })

  it('keeps the text and submits nothing while nothing can be sent', async () => {
    const wrapper = mountCard({}, true)
    await wrapper.get('[data-testid="message-edit-input"]').setValue('Fix all tests')
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    // The runner goes away while the question is open, then before the next try.
    await wrapper.setProps({ disabled: true })
    const confirm = '[data-testid="message-edit-confirm-rerun"]'
    expect(wrapper.get(confirm).attributes('disabled')).toBeDefined()
    await wrapper.setProps({ busy: false })
    expect(wrapper.get('[data-testid="message-edit-save"]').attributes('disabled')).toBeDefined()
    await wrapper.get('[data-testid="message-edit-input"]').trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('submit')).toBeUndefined()

    await wrapper.setProps({ disabled: false })
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([
      ['Fix all tests', { model: 'acme/think', effort: 'low' }],
    ])
  })

  it('confirms before replacing a running turn', async () => {
    const wrapper = mountCard({}, true)
    await wrapper.get('[data-testid="message-edit-save"]').trigger('click')
    expect(wrapper.emitted('submit')).toBeUndefined()
    await wrapper.get('[data-testid="message-edit-confirm-rerun"]').trigger('click')
    expect(wrapper.emitted('submit')).toEqual([
      ['Fix the tests', { model: 'acme/think', effort: 'low' }],
    ])
  })
})
