import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import LoginMenu from './LoginMenu.vue'

const admin = {
  name: 'Admin',
  origin: 'http://localhost:5173',
  username: 'admin@example.com',
  password: 'admin',
  note: '',
}
const files = [{ path: '/workspace/app/.opencuria/test-logins.json', logins: [admin], errors: [] }]
const github = { id: 'gh', name: 'GitHub', username: 'octo' }
const stubs = {
  Popover: {
    props: ['open'],
    emits: ['update:open'],
    template:
      '<div :data-open="String(open)"><button data-testid="toggle" @click="$emit(\'update:open\', !open)" /><slot /></div>',
  },
  PopoverTrigger: { template: '<div><slot /></div>' },
  PopoverContent: { template: '<div data-testid="content"><slot /></div>' },
  LoadingSpinner: { template: '<div data-testid="spinner" />' },
  LoginList: {
    name: 'LoginList',
    props: { testLogins: Array, websiteLogins: Array, busy: Boolean, fillable: Boolean },
    emits: ['fill-test', 'fill-website'],
    template: '<div data-testid="list" />',
  },
}

function mountMenu(props: Record<string, unknown> = {}) {
  return mount(LoginMenu, {
    props: { origin: admin.origin, testLogins: files, loading: false, error: '', ...props },
    global: { stubs },
  })
}

describe('LoginMenu', () => {
  it('asks its owner to load the logins each time it opens', async () => {
    const wrapper = mountMenu()

    await wrapper.get('[data-testid="toggle"]').trigger('click')
    await wrapper.get('[data-testid="toggle"]').trigger('click')
    await wrapper.get('[data-testid="toggle"]').trigger('click')

    expect(wrapper.emitted('open')).toHaveLength(2)
    expect(wrapper.get('[data-testid="login-menu-origin"]').text()).toBe(admin.origin)
  })

  it('lists the logins of the page and passes fills on', () => {
    const wrapper = mountMenu({ websiteLogins: [github], busy: true })
    const list = wrapper.findComponent({ name: 'LoginList' })

    expect(list.props()).toMatchObject({
      testLogins: files,
      websiteLogins: [github],
      busy: true,
      fillable: true,
    })
    list.vm.$emit('fill-test', admin)
    list.vm.$emit('fill-website', github)
    expect(wrapper.emitted('fill-test')).toEqual([[admin]])
    expect(wrapper.emitted('fill-website')).toEqual([[github]])
    expect(wrapper.find('[data-testid="login-menu-empty"]').exists()).toBe(false)
  })

  it('scrolls a long list below the origin of the page', () => {
    const wrapper = mountMenu()
    const list = wrapper.get('[data-testid="list"]')

    expect(list.classes()).toEqual(expect.arrayContaining(['min-h-0', 'overflow-y-auto']))
    expect(list.find('[data-testid="login-menu-origin"]').exists()).toBe(false)
  })

  it.each([
    [{ loading: true }, 'spinner'],
    [{ error: 'The workspace did not answer' }, 'login-menu-error'],
    [{ origin: null }, 'login-menu-no-page'],
    [{ testLogins: [{ ...files[0], logins: [] }] }, 'login-menu-empty'],
  ])('shows %o as %s', (props, testId) => {
    const wrapper = mountMenu(props)

    expect(wrapper.find(`[data-testid="${testId}"]`).exists()).toBe(true)
  })

  it('names where test logins go when a page has none', () => {
    const wrapper = mountMenu({ testLogins: [] })

    expect(wrapper.get('[data-testid="login-menu-empty"]').text()).toContain(
      '.opencuria/test-logins.json',
    )
    expect(wrapper.find('[data-testid="list"]').exists()).toBe(true)
  })
})
