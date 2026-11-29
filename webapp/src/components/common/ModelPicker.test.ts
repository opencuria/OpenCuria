import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import ModelPicker from './ModelPicker.vue'
import type { ProviderModel } from '@opencuria/chat-core/harnessModels'

const models: ProviderModel[] = [
  {
    id: 'openrouter/think',
    name: 'Think',
    provider: 'openrouter',
    reasoning_efforts: ['low', 'high'],
    default_effort: 'high',
    supports_tools: true,
    context_length: 128_000,
    max_output_tokens: 8_192,
  },
  {
    id: 'chatgpt/plain',
    name: 'Plain',
    provider: 'chatgpt',
    reasoning_efforts: [],
    default_effort: '',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-1',
    name: 'Extra 1',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-2',
    name: 'Extra 2',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-3',
    name: 'Extra 3',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-4',
    name: 'Extra 4',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-5',
    name: 'Extra 5',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
  },
  {
    id: 'openrouter/extra-6',
    name: 'Extra 6',
    provider: 'openrouter',
    reasoning_efforts: ['low'],
    default_effort: 'low',
    supports_tools: true,
    context_length: 0,
    max_output_tokens: 0,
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

describe('ModelPicker', () => {

  it('offers agent-default reset only when enabled', async () => {
    const regular = mount(ModelPicker, {
      props: { model: 'openrouter/think', effort: 'high', models },
      global: { stubs },
    })
    expect(regular.find('[data-testid="composer-model-default"]').exists()).toBe(false)
    expect(regular.find('[data-testid="composer-effort-default"]').exists()).toBe(false)

    const scheduled = mount(ModelPicker, {
      props: { model: 'openrouter/think', effort: 'high', models, allowDefault: true },
      global: { stubs },
    })
    await scheduled.find('[data-testid="composer-model-default"]').trigger('click')
    expect(scheduled.emitted('update:model')).toEqual([['']])
    expect(scheduled.emitted('update:effort')).toEqual([['']])
    expect(scheduled.find('[data-testid="composer-effort-default"]').exists()).toBe(true)
  })

  it('does not invent an effort when catalog data arrives for an inherited default model', async () => {
    const wrapper = mount(ModelPicker, {
      props: { model: 'openrouter/think', effort: '', models: [] },
      global: { stubs },
    })
    await wrapper.setProps({ models })
    await nextTick()
    expect(wrapper.emitted('update:effort')).toBeUndefined()
  })
})

describe('ModelPicker recent/all', () => {
  it('defaults to recent (max 6) with an All Models button', () => {
    const wrapper = mount(ModelPicker, {
      props: { model: 'openrouter/think', effort: 'high', models },
      global: { stubs },
    })
    // 8 in catalog, only first 6 visible in Recent mode.
    expect(wrapper.text()).toContain('Think')
    expect(wrapper.text()).not.toContain('Extra 6')
    const all = wrapper.find('[data-testid="composer-model-show-all"]')
    expect(all.exists()).toBe(true)
    expect(all.text()).toContain('All Models (8)')
    expect(wrapper.text()).toContain('Recent')
  })

  it('searches the full catalog even in recent mode', async () => {
    const wrapper = mount(ModelPicker, {
      props: { model: '', effort: '', models },
      global: { stubs },
    })
    await wrapper.find('[data-testid="composer-model-search"]').setValue('extra-6')
    expect(wrapper.text()).toContain('Extra 6')
    expect(wrapper.text()).not.toContain('Think')
    expect(wrapper.find('[data-testid="composer-model-show-all"]').exists()).toBe(false)
  })

  it('restores the last-used effort when selecting a model', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        model: '',
        effort: 'low',
        models,
        recentModels: [models[0]!],
        recentEfforts: [{ id: 'openrouter/think', effort: 'high' }],
      },
      global: { stubs },
    })
    await wrapper.find('[data-testid="composer-model-openrouter/think"]').trigger('click')
    expect(wrapper.emitted('update:model')).toEqual([['openrouter/think']])
    expect(wrapper.emitted('update:effort')).toEqual([['high']])
  })
})

describe('ModelPicker settings', () => {

  it('does not mistake inherited Medium strategy for an explicit fixed effort', async () => {
    const wrapper = mount(ModelPicker, {
      props: {
        model: '',
        effort: 'medium',
        models: [{ ...models[0]!, reasoning_efforts: ['low', 'medium', 'high'] }],
        inheritedEffortOptions: [{ value: 'medium', label: 'Medium' }],
        effortFallback: 'model-default',
      },
      global: { stubs },
    })
    await wrapper.get('[data-testid="composer-model-openrouter/think"]').trigger('click')
    expect(wrapper.emitted('update:effort')).toEqual([['high']])
  })

  it('ignores changes from already-open content after becoming disabled', async () => {
    const wrapper = mount(ModelPicker, {
      props: { model: 'openrouter/think', effort: 'high', models },
      global: { stubs },
    })
    await wrapper.setProps({ disabled: true })
    await wrapper.get('[data-testid="composer-model-chatgpt/plain"]').trigger('click')
    await wrapper.get('[data-testid="composer-effort-low"]').trigger('click')
    expect(wrapper.emitted('update:model')).toBeUndefined()
    expect(wrapper.emitted('update:effort')).toBeUndefined()
  })

  it('never changes the value on mount or disables the saved setting on missing catalog data', () => {
    const wrapper = mount(ModelPicker, {
      props: {
        model: 'custom/model',
        effort: 'high',
        models: [],
        manualFallback: true,
        inputId: 'model-setting',
        variant: 'field',
        disabled: true,
      },
      global: { stubs },
    })
    expect(wrapper.get('#model-setting').attributes('disabled')).toBeDefined()
    expect(wrapper.emitted('update:model')).toBeUndefined()
    expect(wrapper.emitted('update:effort')).toBeUndefined()
  })
})
