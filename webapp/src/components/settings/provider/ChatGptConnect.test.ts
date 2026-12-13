import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ChatGptConnect from './ChatGptConnect.vue'

const CopyButtonStub = {
  name: 'CopyButton',
  props: ['text'],
  template: '<button><slot /></button>',
}

interface ConnectProps {
  pending?: boolean
  error?: string | null
  saving?: boolean
  ready?: boolean
  reconnect?: boolean
}

function mountConnect(props: ConnectProps = {}) {
  return mount(ChatGptConnect, {
    props: {
      pending: false,
      userCode: 'ABCD-1234',
      verificationUrl: 'https://auth.openai.com/device',
      error: null,
      saving: false,
      ready: true,
      reconnect: false,
      ...props,
    },
    global: {
      stubs: { CopyButton: CopyButtonStub, LoadingSpinner: { template: '<i class="spin" />' } },
    },
  })
}

describe('ChatGptConnect', () => {
  it('starts the device sign-in or reconnects', async () => {
    const wrapper = mountConnect()
    const connect = wrapper.get('[data-testid="chatgpt-connect"]')
    expect(connect.text()).toBe('Connect with ChatGPT')
    await connect.trigger('click')
    expect(wrapper.emitted('connect')).toHaveLength(1)
    expect(mountConnect({ reconnect: true }).get('[data-testid="chatgpt-connect"]').text()).toBe(
      'Reconnect with ChatGPT',
    )
  })

  it('needs a name and shows progress and errors', () => {
    expect(
      mountConnect({ ready: false }).get('[data-testid="chatgpt-connect"]').attributes('disabled'),
    ).toBeDefined()
    const saving = mountConnect({ saving: true })
    expect(saving.find('.spin').exists()).toBe(true)
    expect(saving.get('[data-testid="chatgpt-connect"]').attributes('disabled')).toBeDefined()
    expect(mountConnect({ error: 'Code expired' }).text()).toContain('Code expired')
  })

  it('shows the code to enter at OpenAI while waiting', () => {
    const wrapper = mountConnect({ pending: true, error: 'hidden' })
    expect(wrapper.get('[data-testid="chatgpt-user-code"]').text()).toBe('ABCD-1234')
    expect(wrapper.getComponent(CopyButtonStub).props('text')).toBe('ABCD-1234')
    const link = wrapper.get('a')
    expect(link.attributes('href')).toBe('https://auth.openai.com/device')
    expect(link.attributes('rel')).toBe('noopener noreferrer')
    expect(wrapper.find('[data-testid="chatgpt-connect"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('hidden')
  })
})
