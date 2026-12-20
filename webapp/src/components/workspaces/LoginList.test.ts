import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import LoginList from './LoginList.vue'

const admin = {
  name: 'Admin',
  origin: 'http://localhost:5173',
  username: 'admin@example.com',
  password: 'admin',
  note: 'Role admin',
}
const files = [
  {
    path: '/workspace/app/.opencuria/test-logins.json',
    logins: [admin],
    errors: ['Login 2: name is missing'],
  },
]
const github = { id: 'gh', name: 'GitHub', username: 'octo' }
const stubs = {
  CopyButton: {
    props: ['text', 'label'],
    template: '<button :data-text="text" :data-label="label" />',
  },
}

describe('LoginList', () => {
  it('shows and copies test logins and their skipped entries', () => {
    const wrapper = mount(LoginList, {
      props: { testLogins: files, showPaths: true },
      global: { stubs },
    })

    expect(wrapper.get('[data-testid="login-list-username"]').text()).toBe('admin@example.com')
    expect(wrapper.get('[data-testid="login-list-password"]').text()).toBe('admin')
    expect(wrapper.text()).toContain('Role admin')
    expect(
      wrapper
        .findAll('[data-testid^="login-list-copy"]')
        .map((button) => [button.attributes('data-label'), button.attributes('data-text')]),
    ).toEqual([
      ['user name', 'admin@example.com'],
      ['password', 'admin'],
    ])
    expect(wrapper.text()).toContain(
      'http://localhost:5173 · /workspace/app/.opencuria/test-logins.json',
    )
    expect(wrapper.get('[data-testid="login-list-errors"]').text()).toBe(
      '/workspace/app/.opencuria/test-logins.json: Login 2: name is missing',
    )
    // Lists without a page only copy.
    expect(wrapper.find('[data-testid="login-list-fill-test"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('Store real accounts as website logins.')
  })

  it('fills test logins and website logins, never showing website secrets', async () => {
    const wrapper = mount(LoginList, {
      props: { testLogins: files, websiteLogins: [github], fillable: true },
      global: { stubs },
    })

    await wrapper.get('[data-testid="login-list-fill-test"]').trigger('click')
    await wrapper.get('[data-testid="login-list-fill-website"]').trigger('click')

    expect(wrapper.emitted('fill-test')).toEqual([[admin]])
    expect(wrapper.emitted('fill-website')).toEqual([[github]])
    const website = wrapper.get('[data-testid="login-list-website"]')
    expect(website.text()).toContain('GitHub')
    expect(website.text()).toContain('octo')
    expect(website.find('[data-testid^="login-list-copy"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('http://localhost:5173 ·')
  })

  it('waits with every fill while one runs', async () => {
    const wrapper = mount(LoginList, {
      props: { testLogins: files, websiteLogins: [github], fillable: true, busy: true },
      global: { stubs },
    })

    for (const button of wrapper.findAll('[data-testid^="login-list-fill"]')) {
      expect(button.attributes('disabled')).toBeDefined()
    }
    await wrapper.setProps({ testLogins: [], websiteLogins: [] })
    expect(wrapper.find('li').exists()).toBe(false)
  })
})
