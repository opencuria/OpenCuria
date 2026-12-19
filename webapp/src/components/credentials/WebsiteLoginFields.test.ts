import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { emptyWebsiteLoginForm } from '@opencuria/chat-core/websiteLogins'

import WebsiteLoginFields from './WebsiteLoginFields.vue'

function mountFields(editing = false) {
  const form = emptyWebsiteLoginForm('me@example.com', ['https://a.test'])
  const wrapper = mount(WebsiteLoginFields, {
    props: {
      modelValue: form,
      editing,
      'onUpdate:modelValue': (value: typeof form) => wrapper.setProps({ modelValue: value }),
    },
  })
  return { wrapper, form }
}

describe('WebsiteLoginFields', () => {
  it('edits a new login with masked secrets and explains the limits', async () => {
    const { wrapper, form } = mountFields()
    expect(wrapper.get<HTMLInputElement>('#website-login-username').element.value).toBe(
      'me@example.com',
    )
    expect(wrapper.get('#website-login-password').attributes('type')).toBe('password')
    expect(wrapper.get('#website-login-totp').attributes('type')).toBe('password')
    expect(wrapper.find('#website-login-remove-totp').exists()).toBe(false)
    expect(wrapper.get('[data-testid="website-login-hint"]').text()).toContain('without seeing it')

    await wrapper.get('#website-login-password').setValue('secret')
    await wrapper.get('#website-login-origins').setValue('https://a.test\nhttps://b.test')

    expect(form.password).toBe('secret')
    expect(form.origins).toBe('https://a.test\nhttps://b.test')
  })

  it('keeps stored secrets unless replaced and can remove the seed when editing', () => {
    const { wrapper } = mountFields(true)
    expect(wrapper.get('#website-login-password').attributes('placeholder')).toBe(
      'Leave empty to keep the current password',
    )
    expect(wrapper.get('#website-login-totp').attributes('placeholder')).toBe(
      'Leave empty to keep the current seed',
    )
    expect(wrapper.find('#website-login-remove-totp').exists()).toBe(true)
  })
})
