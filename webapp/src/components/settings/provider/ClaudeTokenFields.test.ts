import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ClaudeTokenFields from './ClaudeTokenFields.vue'

const TabsStub = {
  name: 'Tabs',
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div><slot /></div>',
}

function mountFields(keepsToken: boolean) {
  const wrapper = mount(ClaudeTokenFields, {
    props: {
      keepsToken,
      authType: 'api_token' as const,
      token: '',
      'onUpdate:authType': (value: 'api_token' | 'subscription_token') =>
        wrapper.setProps({ authType: value }),
      'onUpdate:token': (value: string) => wrapper.setProps({ token: value }),
    },
    global: { stubs: { Tabs: TabsStub, TabsList: true, TabsTrigger: true } },
  })
  return wrapper
}

describe('ClaudeTokenFields', () => {
  it('names the token by its kind and takes a new one', async () => {
    const wrapper = mountFields(false)
    expect(wrapper.text()).toContain('Anthropic API token')
    expect(wrapper.get('#claude-token').attributes('placeholder')).toBe(
      'Paste your Anthropic token',
    )
    wrapper.getComponent(TabsStub).vm.$emit('update:modelValue', 'subscription_token')
    await wrapper.vm.$nextTick()
    expect(wrapper.props('authType')).toBe('subscription_token')
    expect(wrapper.text()).toContain('Anthropic subscription token')
    await wrapper.get('#claude-token').setValue('sk-ant')
    expect(wrapper.props('token')).toBe('sk-ant')
  })

  it('keeps a saved token when left blank', () => {
    expect(mountFields(true).get('#claude-token').attributes('placeholder')).toBe(
      'Leave blank to keep existing token',
    )
  })
})
