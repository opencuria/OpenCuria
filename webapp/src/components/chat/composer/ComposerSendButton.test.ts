import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import ComposerSendButton from './ComposerSendButton.vue'

const SendLaterMenuStub = {
  name: 'SendLaterMenu',
  props: ['disabled'],
  emits: ['pick'],
  template: '<div><slot /></div>',
}

function mountSend(canSend: boolean) {
  return mount(ComposerSendButton, {
    props: { canSend, title: 'Send message' },
    global: { stubs: { SendLaterMenu: SendLaterMenuStub } },
  })
}

describe('ComposerSendButton', () => {
  it('sends now or schedules the picked time', async () => {
    const wrapper = mountSend(true)
    const send = wrapper.get('[data-testid="composer-send"]')
    expect(send.attributes('aria-label')).toBe('Send message')
    expect(send.classes()).toContain('bg-primary')
    await send.trigger('click')
    const at = new Date('2026-12-08T09:00:00Z')
    wrapper.getComponent(SendLaterMenuStub).vm.$emit('pick', at)
    expect(wrapper.emitted('send')).toHaveLength(1)
    expect(wrapper.emitted('schedule')).toEqual([[at]])
  })

  it('disables both halves while nothing can be sent', async () => {
    const wrapper = mountSend(false)
    expect(wrapper.getComponent(SendLaterMenuStub).props('disabled')).toBe(true)
    expect(wrapper.get('[data-testid="composer-send-later"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="composer-send"]').classes()).toContain('bg-muted')
    await wrapper.get('[data-testid="composer-send"]').trigger('click')
    expect(wrapper.emitted('send')).toBeUndefined()
  })
})
