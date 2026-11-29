import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'

import AgentConfigTab from './AgentConfigTab.vue'
import * as agentConfigs from '@/lib/agentConfigs'
import * as providerCatalog from '@/lib/providerCatalog'
import * as harnessApi from '@/services/harness.api'
import type { AgentConfig } from '@opencuria/chat-core/harnessAgents'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())
async function autosave() {
  await vi.advanceTimersByTimeAsync(500)
  await flushPromises()
}

vi.mock('vue-sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const catalog: ProviderModel[] = [
  {
    id: 'openrouter/model-big',
    name: 'Big',
    provider: 'openrouter',
    reasoning_efforts: ['low', 'medium', 'high'],
    default_effort: 'medium',
    supports_tools: true,
    context_length: 128_000,
    max_output_tokens: 8_192,
  },
]

const configs: AgentConfig[] = [
  {
    agent: 'build',
    mode: 'primary',
    description: 'Build',
    model: 'openrouter/model-big',
    effort: 'high',
    inherit_model: false,
    effort_strategy: 'fixed',
  },
  {
    agent: 'plan',
    mode: 'primary',
    description: 'Plan',
    model: 'openrouter/model-big',
    effort: '',
    inherit_model: false,
    effort_strategy: 'fixed',
  },
  {
    agent: 'general',
    mode: 'subagent',
    description: 'General',
    model: '',
    effort: '',
    inherit_model: true,
    effort_strategy: 'inherit',
  },
  {
    agent: 'explore',
    mode: 'subagent',
    description: 'Explore',
    model: '',
    effort: '',
    inherit_model: true,
    effort_strategy: 'lowest',
  },
  {
    agent: 'computeruse',
    mode: 'subagent',
    description: 'CU',
    model: 'openrouter/model-big',
    effort: '',
    inherit_model: false,
    effort_strategy: 'fixed',
  },
]

const stubs = {
  DropdownMenu: { template: '<div><slot /></div>' },
  DropdownMenuTrigger: { template: '<div><slot /></div>' },
  DropdownMenuContent: { template: '<div><slot /></div>' },
  DropdownMenuItem: { template: '<button type="button"><slot /></button>' },
  DropdownMenuSub: { template: '<div><slot /></div>' },
  DropdownMenuSubTrigger: { template: '<div><slot /></div>' },
  DropdownMenuSubContent: { template: '<div><slot /></div>' },
}

function mountTab() {
  setActivePinia(createPinia())
  return mount(AgentConfigTab, {
    global: {
      stubs: {
        ...stubs,
        ComputerUseConfigPanel: { template: '<div data-testid="computer-use-config-panel" />' },
      },
    },
  })
}

describe('AgentConfigTab', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.restoreAllMocks()
    vi.clearAllMocks()
    agentConfigs.resetAgentConfigsCache()
    providerCatalog.resetProviderCatalogCache()
    vi.spyOn(agentConfigs, 'loadAgentConfigsCached').mockResolvedValue(configs)
    vi.spyOn(providerCatalog, 'loadProviderModelsCached').mockResolvedValue(catalog)
    vi.spyOn(harnessApi, 'getSubagentConfig').mockResolvedValue({ max_depth: 2 })
    vi.spyOn(harnessApi, 'saveSubagentConfig').mockImplementation(async (payload) => payload)
    vi.spyOn(harnessApi, 'saveAgentConfigs').mockImplementation(async (payload) =>
      configs.map(
        (config) =>
          ({
            ...config,
            ...payload.find((item) => item.agent === config.agent),
          }) as AgentConfig,
      ),
    )
  })

  it('autosaves normalized inherit payload without success toast spam', async () => {
    const wrapper = mountTab()
    await flushPromises()
    // Make dirty: switch computeruse to inherit.
    await wrapper
      .get('[data-testid="agent-row-computeruse"] [data-testid="composer-model-default"]')
      .trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="agent-configs-status"]').text()).toBe('Waiting to save…')
    await autosave()
    await flushPromises()
    const save = vi.mocked(harnessApi.saveAgentConfigs)
    expect(save).toHaveBeenCalled()
    expect(harnessApi.saveSubagentConfig).not.toHaveBeenCalled()
    const payload = save.mock.calls[0]![0]
    expect(payload).toHaveLength(1)
    const cu = payload.find((c) => c.agent === 'computeruse')!
    expect(cu.model).toBe('')
    expect(cu.inherit_model).toBe(true)
    expect(toast.success).not.toHaveBeenCalled()
  })

  it('preserves inherited effort strategies across model selection and saves fixed defaults', async () => {
    const wrapper = mountTab()
    await flushPromises()
    const row = wrapper.get('[data-testid="agent-row-explore"]')
    await row.get('[data-testid="composer-effort-highest"]').trigger('click')
    await row.get('[data-testid="composer-model-openrouter/model-big"]').trigger('click')
    await autosave()
    await flushPromises()
    expect(vi.mocked(harnessApi.saveAgentConfigs).mock.calls[0]![0]).toContainEqual({
      agent: 'explore',
      model: 'openrouter/model-big',
      effort: 'medium',
      inherit_model: false,
      effort_strategy: 'fixed',
    })
    // Saved fixed configs carry no relative strategy: choose one and check
    // that reselecting the model keeps it.
    await row.get('[data-testid="composer-model-default"]').trigger('click')
    await row.get('[data-testid="composer-effort-lowest"]').trigger('click')
    await row.get('[data-testid="composer-model-default"]').trigger('click')
    expect(row.get('[data-testid="composer-effort-row"]').text()).toContain('Lowest')
    await autosave()
    await flushPromises()
    expect(vi.mocked(harnessApi.saveAgentConfigs).mock.lastCall![0]).toContainEqual({
      agent: 'explore',
      model: '',
      effort: '',
      inherit_model: true,
      effort_strategy: 'lowest',
    })
  })

  it('saves depth alone without primary models and reloads persisted depth', async () => {
    vi.mocked(agentConfigs.loadAgentConfigsCached).mockResolvedValue([])
    let persisted = { max_depth: 2 }
    vi.mocked(harnessApi.getSubagentConfig).mockImplementation(async () => persisted)
    vi.mocked(harnessApi.saveSubagentConfig).mockImplementation(async (payload) => {
      persisted = payload
      return persisted
    })
    const wrapper = mountTab()
    await flushPromises()
    await wrapper.get('[data-testid="subagent-max-depth"]').setValue('3')
    expect(wrapper.get('[data-testid="subagent-depth-status"]').text()).toBe('Waiting to save…')
    await autosave()
    await flushPromises()
    expect(harnessApi.saveSubagentConfig).toHaveBeenCalledWith({ max_depth: 3 })
    expect(harnessApi.saveAgentConfigs).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="subagent-depth-status"]').text()).toBe('All changes saved')
    wrapper.unmount()
    const reloaded = mountTab()
    await flushPromises()
    expect(
      (reloaded.get('[data-testid="subagent-max-depth"]').element as HTMLInputElement).value,
    ).toBe('3')
  })

  it.each(['0', '-1', '1.5', '', '2147483648'])(
    'rejects invalid depth %j inline and remains dirty',
    async (value) => {
      const wrapper = mountTab()
      await flushPromises()
      await wrapper.get('[data-testid="subagent-max-depth"]').setValue(value)
      expect(wrapper.get('[data-testid="subagent-depth-error"]').text()).toContain(
        'Enter an integer',
      )
      expect(wrapper.get('[data-testid="subagent-depth-status"]').text()).toBe('Check your input')
      expect(wrapper.find('[data-testid="save-agent-configs"]').exists()).toBe(false)
      await autosave()
      expect(harnessApi.saveSubagentConfig).not.toHaveBeenCalled()
      expect(harnessApi.saveAgentConfigs).not.toHaveBeenCalled()
    },
  )

  it('retains depth input and dirty state on save failure', async () => {
    vi.mocked(harnessApi.saveSubagentConfig).mockRejectedValueOnce(new Error('depth failed'))
    const wrapper = mountTab()
    await flushPromises()
    await wrapper.get('[data-testid="subagent-max-depth"]').setValue('5')
    await autosave()
    await flushPromises()
    expect(
      (wrapper.get('[data-testid="subagent-max-depth"]').element as HTMLInputElement).value,
    ).toBe('5')
    expect(wrapper.get('[data-testid="subagent-depth-status"]').text()).toContain('depth failed')
    expect(toast.error).toHaveBeenCalledWith('Failed to save agent settings', {
      description: 'depth failed',
      duration: 8000,
    })
  })

  it.each(['models', 'depth'])(
    'reflects partial success when %s save fails and retries only failure',
    async (failed) => {
      if (failed === 'models')
        vi.mocked(harnessApi.saveAgentConfigs).mockRejectedValueOnce(new Error('failed'))
      else vi.mocked(harnessApi.saveSubagentConfig).mockRejectedValueOnce(new Error('failed'))
      const wrapper = mountTab()
      await flushPromises()
      await wrapper.get('[data-testid="subagent-max-depth"]').setValue('3')
      await wrapper
        .get('[data-testid="agent-row-computeruse"] [data-testid="composer-model-default"]')
        .trigger('click')
      await autosave()
      await flushPromises()
      const status = wrapper.get(
        `[data-testid="${failed === 'models' ? 'agent-configs-status' : 'subagent-depth-status'}"]`,
      )
      expect(status.text()).toContain('failed')
      expect(toast.error).toHaveBeenCalled()
      await status.get('button').trigger('click')
      await flushPromises()
      expect(harnessApi.saveAgentConfigs).toHaveBeenCalledTimes(failed === 'models' ? 2 : 1)
      expect(harnessApi.saveSubagentConfig).toHaveBeenCalledTimes(failed === 'depth' ? 2 : 1)
      expect(wrapper.get('[data-testid="agent-configs-status"]').text()).toBe('All changes saved')
    },
  )
})
