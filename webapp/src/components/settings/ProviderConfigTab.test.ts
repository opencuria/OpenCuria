import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import ProviderConfigTab from './ProviderConfigTab.vue'
import ProviderConnectionDialog from './ProviderConnectionDialog.vue'
import ModelPicker from '@/components/common/ModelPicker.vue'
import * as harnessApi from '@/services/harness.api'
import * as providerCatalog from '@/services/providerCatalog'
import { getVoiceSettings } from '@/services/voice.api'
import { useAuthStore } from '@/stores/auth'
import { toast } from 'vue-sonner'
import type { ProviderAccount } from '@opencuria/chat-core/providerAccounts'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'
import { buildProviderAccount } from '@opencuria/chat-core/providerAccounts.fixtures'
import { buildVoiceSettings } from '@opencuria/client/types/voice.fixtures'
import { present } from '@/components/queries.fixtures'

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
async function autosave() {
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}

vi.mock('@/services/voice.api', () => ({ getVoiceSettings: vi.fn() }))

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

vi.mock('@/services/harness.api', async () => {
  const actual =
    await vi.importActual<typeof import('@/services/harness.api')>('@/services/harness.api')
  return {
    ...actual,
    getProviderConfig: vi.fn(),
    saveProviderConfig: vi.fn(),
    listProviderAccounts: vi.fn(),
  }
})

const account: ProviderAccount = buildProviderAccount({
  id: 'account-openrouter-1',
  label: 'Personal',
  api_key_hint: '••••cdef',
})
const catalog: ProviderModel[] = [
  {
    id: 'openrouter/model-big',
    name: 'Big',
    provider: 'openrouter',
    reasoning_efforts: ['high'],
    default_effort: 'high',
    supports_tools: true,
    context_length: 128000,
    max_output_tokens: 8000,
  },
]
const stubs = {
  ProviderConnectionDialog: {
    name: 'ProviderConnectionDialog',
    props: ['open', 'provider', 'accounts', 'isAdmin'],
    emits: ['update:open', 'changed'],
    template: '<div data-testid="provider-account-dialog" />',
  },
}

function mountTab(admin = true) {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  auth.organizations = [
    { id: 'org-1', name: 'Org', slug: 'org', role: admin ? 'admin' : 'member', created_at: '' },
  ]
  auth.activeOrganizationId = 'org-1'
  return mount(ProviderConfigTab, { global: { stubs } })
}

const config = {
  small_model: 'openrouter/model-big',
  small_effort: '',
  speech_model: '',
  voice_cleanup_model: '',
}

describe('ProviderConfigTab', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.clearAllMocks()
    vi.spyOn(providerCatalog, 'loadProviderModelsCached').mockResolvedValue(catalog)
    vi.spyOn(providerCatalog, 'loadEngineModelsCached').mockResolvedValue([])
    vi.mocked(harnessApi.getProviderConfig).mockResolvedValue(config)
    vi.mocked(harnessApi.saveProviderConfig).mockImplementation((payload) =>
      Promise.resolve({
        ...config,
        ...payload,
        speech_model: payload.speech_model ?? '',
        voice_cleanup_model: payload.voice_cleanup_model ?? '',
      }),
    )
    vi.mocked(harnessApi.listProviderAccounts).mockResolvedValue([account])
    vi.mocked(getVoiceSettings).mockResolvedValue(
      buildVoiceSettings({
        default_model: 'openrouter/speech',
        cleanup_model: config.small_model,
        models: [{ id: 'openrouter/speech', name: 'Speech' }],
        max_duration_ms: 300000,
        max_audio_bytes: 1500000,
      }),
    )
  })

  it('saves the small model and effort', async () => {
    const wrapper = mountTab()
    await flushPromises()
    const picker = wrapper.findComponent(ModelPicker)
    await picker.vm.$emit('update:model', 'openrouter/model-next')
    await flushPromises()

    expect(wrapper.find('[data-testid="defaults-status"]').text()).toBe('Waiting to save…')
    await autosave()
    await flushPromises()

    expect(harnessApi.saveProviderConfig).toHaveBeenCalledWith({
      small_model: 'openrouter/model-next',
      small_effort: '',
      speech_model: '',
      voice_cleanup_model: '',
    })
    expect(wrapper.find('[data-testid="defaults-status"]').text()).toBe('All changes saved')
  })

  it('persists speech and cleanup choices through the existing defaults endpoint', async () => {
    const wrapper = mountTab()
    await flushPromises()
    const speech = present(
      wrapper
        .findAllComponents(ModelPicker)
        .find((picker) => picker.props('inputId') === 'provider-speech-model'),
    )
    const cleanup = present(
      wrapper
        .findAllComponents(ModelPicker)
        .find((picker) => picker.props('inputId') === 'provider-voice-cleanup-model'),
    )
    expect(speech.props('models').map((model) => model.id)).toEqual(['openrouter/speech'])
    expect(speech.props('showEffort')).toBe(false)
    await speech.vm.$emit('update:model', 'openrouter/speech')
    await cleanup.vm.$emit('update:model', 'openrouter/cleaner')
    await autosave()
    expect(harnessApi.saveProviderConfig).toHaveBeenCalledExactlyOnceWith({
      ...config,
      speech_model: 'openrouter/speech',
      voice_cleanup_model: 'openrouter/cleaner',
    })
    expect(wrapper.get('[data-testid="voice-defaults-status"]').text()).toBe('All changes saved')
  })

  it('shows members their accounts but none of the organization-wide defaults', async () => {
    const wrapper = mountTab(false)
    await flushPromises()
    expect(wrapper.find('[data-testid="provider-manage-openrouter"]').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('Small Model')
    expect(wrapper.text()).not.toContain('Voice input')
    expect(wrapper.find('#provider-small-model').exists()).toBe(false)
    expect(harnessApi.getProviderConfig).not.toHaveBeenCalled()
    expect(getVoiceSettings).not.toHaveBeenCalled()
    await vi.runAllTimersAsync()
    expect(harnessApi.saveProviderConfig).not.toHaveBeenCalled()
  })

  it('does not replace a newer autosaved model with a stale account refresh', async () => {
    const wrapper = mountTab()
    await flushPromises()
    let finishRefresh!: (value: typeof config) => void
    vi.mocked(harnessApi.getProviderConfig).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishRefresh = resolve
        }),
    )
    wrapper.findComponent(ProviderConnectionDialog).vm.$emit('changed')
    await flushPromises()
    wrapper.findComponent(ModelPicker).vm.$emit('update:model', 'openrouter/new-model')
    await flushPromises()
    await autosave()
    finishRefresh(config)
    await flushPromises()
    expect(wrapper.findComponent(ModelPicker).props('model')).toBe('openrouter/new-model')
    expect(wrapper.get('[data-testid="defaults-status"]').text()).toBe('All changes saved')
    expect(harnessApi.saveProviderConfig).toHaveBeenCalledTimes(1)
  })

  it('surfaces default-model save failures through notifications', async () => {
    vi.mocked(harnessApi.saveProviderConfig).mockRejectedValue(new Error('backend down'))
    const wrapper = mountTab()
    await flushPromises()
    const picker = wrapper.findComponent(ModelPicker)
    await picker.vm.$emit('update:model', 'openrouter/other')
    await autosave()
    await flushPromises()

    expect(toast.error).toHaveBeenCalledWith('Failed to save default models', {
      description: 'backend down',
      duration: 8000,
    })
    expect(wrapper.find('[data-testid="defaults-status"]').text()).toContain('backend down')
    expect(wrapper.find('[data-testid="defaults-status"] button').text()).toBe('Retry')
  })

  it('ignores stale organization loads when the user changes organization quickly', async () => {
    let resolveFirst!: (rows: ProviderAccount[]) => void
    vi.mocked(harnessApi.listProviderAccounts)
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
      .mockResolvedValueOnce([{ ...account, id: 'org-b', label: 'Org B' }])
    const wrapper = mountTab()
    await flushPromises()
    const auth = useAuthStore()
    auth.organizations = [
      { id: 'org-1', name: 'Org', slug: 'org', role: 'admin', created_at: '' },
      { id: 'org-2', name: 'Other', slug: 'other', role: 'member', created_at: '' },
    ]
    auth.setActiveOrganization('org-2')
    await flushPromises()
    resolveFirst([account])
    await flushPromises()

    expect(wrapper.find('[data-testid="provider-detail-openrouter"]').text()).toContain('Org B')
    expect(wrapper.find('[data-testid="provider-detail-openrouter"]').text()).not.toContain(
      'Personal · Personal',
    )
    expect(wrapper.findComponent(ProviderConnectionDialog).props('isAdmin')).toBe(false)

    auth.setActiveOrganization('org-1')
    await flushPromises()
    await wrapper.find('[data-testid="provider-manage-openrouter"]').trigger('click')
    expect(wrapper.findComponent(ProviderConnectionDialog).props('open')).toBe(true)
    auth.setActiveOrganization('org-2')
    await flushPromises()
    expect(wrapper.findComponent(ProviderConnectionDialog).props('open')).toBe(false)
  })
})
