import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import PluginAboutFields from './PluginAboutFields.vue'

const TabsStub = {
  name: 'Tabs',
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div :data-scope="modelValue"><slot /></div>',
}

function mountFields(canShare: boolean, disabled = false) {
  const wrapper = mount(PluginAboutFields, {
    props: {
      scope: 'personal' as const,
      canShare,
      disabled,
      name: 'Playwright',
      description: '',
      'onUpdate:name': (value: string) => wrapper.setProps({ name: value }),
      'onUpdate:description': (value: string) => wrapper.setProps({ description: value }),
    },
    global: {
      stubs: {
        Tabs: TabsStub,
        TabsList: { template: '<div><slot /></div>' },
        TabsTrigger: { template: '<button type="button"><slot /></button>' },
      },
    },
  })
  return wrapper
}

describe('PluginAboutFields', () => {
  it('edits name and description', async () => {
    const wrapper = mountFields(false)
    await wrapper.get('[data-testid="plugin-name"]').setValue('Browser')
    await wrapper.get('[data-testid="plugin-description"]').setValue('Drives a browser')
    expect(wrapper.props('name')).toBe('Browser')
    expect(wrapper.props('description')).toBe('Drives a browser')
    expect(wrapper.findComponent(TabsStub).exists()).toBe(false)
  })

  it('lets admins creating a plugin choose who may use it', () => {
    const wrapper = mountFields(true)
    const tabs = wrapper.getComponent(TabsStub)
    expect(tabs.props('modelValue')).toBe('personal')
    tabs.vm.$emit('update:modelValue', 'organization')
    expect(wrapper.emitted('scope')).toEqual([['organization']])
  })

  it('locks the fields while saving', () => {
    const wrapper = mountFields(false, true)
    expect(wrapper.get('[data-testid="plugin-name"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="plugin-description"]').attributes('disabled')).toBeDefined()
  })
})
