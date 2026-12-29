import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import DesktopLoginMenu from './DesktopLoginMenu.vue'
import { desktopLogins, fillDesktopLogin } from '@/services/logins.api'
import { useDesktopStore } from '@/stores/desktop'
import { desktopViewerClientId } from '@/stores/desktopViewer'
import { useNotificationStore } from '@/stores/notifications'

vi.mock('@/services/logins.api', () => ({ desktopLogins: vi.fn(), fillDesktopLogin: vi.fn() }))
vi.mock('vue-sonner', async () => (await import('@/stores/processes.fixtures')).sonnerModule)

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
  LoginMenu: {
    name: 'LoginMenu',
    props: ['origin', 'testLogins', 'websiteLogins', 'loading', 'error', 'busy', 'disabled'],
    emits: ['open', 'fill-test', 'fill-website'],
    template: '<div />',
  },
}

function mountMenu() {
  const wrapper = mount(DesktopLoginMenu, { global: { stubs } })
  return { wrapper, menu: wrapper.findComponent({ name: 'LoginMenu' }) }
}

describe('DesktopLoginMenu', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    useDesktopStore().setConnected('ws-1', '/ws/desktop/ws-1/')
    vi.clearAllMocks()
    vi.mocked(desktopLogins).mockResolvedValue({
      origin: admin.origin,
      test_logins: files,
      website_logins: [github],
    })
    vi.mocked(fillDesktopLogin).mockResolvedValue({
      status: 'filled',
      origin: admin.origin,
      filled: ['username', 'password'],
    })
  })

  it('loads the logins of the active tab when the menu opens', async () => {
    const { menu } = mountMenu()

    menu.vm.$emit('open')
    await nextTick()
    expect(menu.props('loading')).toBe(true)
    await flushPromises()

    expect(desktopLogins).toHaveBeenCalledWith('ws-1')
    expect(menu.props()).toMatchObject({
      origin: admin.origin,
      testLogins: files,
      websiteLogins: [github],
      loading: false,
      error: '',
    })
  })

  it('fills a test or website login of the tab it showed for this viewer', async () => {
    const { menu } = mountMenu()
    const success = vi.spyOn(useNotificationStore(), 'success')
    menu.vm.$emit('open')
    await flushPromises()

    menu.vm.$emit('fill-test', admin)
    await nextTick()
    expect(menu.props('busy')).toBe(true)
    await flushPromises()
    menu.vm.$emit('fill-website', github)
    await flushPromises()

    expect(vi.mocked(fillDesktopLogin).mock.calls).toEqual([
      [
        'ws-1',
        { viewer_client_id: desktopViewerClientId, origin: admin.origin, test_login: 'Admin' },
      ],
      [
        'ws-1',
        { viewer_client_id: desktopViewerClientId, origin: admin.origin, credential_id: 'gh' },
      ],
    ])
    expect(success).toHaveBeenCalledWith('Login filled', 'Check the page and sign in.')
    expect(menu.props('busy')).toBe(false)
  })

  it('reports fills that did not happen and failed requests', async () => {
    const { menu } = mountMenu()
    const notifications = useNotificationStore()
    const info = vi.spyOn(notifications, 'info')
    const error = vi.spyOn(notifications, 'error')
    menu.vm.$emit('open')
    await flushPromises()

    vi.mocked(fillDesktopLogin).mockResolvedValueOnce({
      status: 'origin_changed',
      origin: 'http://localhost:3000',
      filled: [],
    })
    menu.vm.$emit('fill-test', admin)
    await flushPromises()
    vi.mocked(fillDesktopLogin).mockRejectedValueOnce(
      new Error('Another user controls the desktop'),
    )
    menu.vm.$emit('fill-test', admin)
    await flushPromises()

    expect(info).toHaveBeenCalledWith('The tab changed', 'Open the login menu again.')
    expect(error).toHaveBeenCalledWith(
      'Could not fill the login',
      'Another user controls the desktop',
    )
  })

  it('fills nothing before the menu knew a tab and shows load errors', async () => {
    vi.mocked(desktopLogins).mockRejectedValueOnce(new Error('The workspace did not answer'))
    const { menu } = mountMenu()

    menu.vm.$emit('fill-test', admin)
    menu.vm.$emit('open')
    await flushPromises()

    expect(fillDesktopLogin).not.toHaveBeenCalled()
    expect(menu.props('error')).toBe('The workspace did not answer')
  })

  it('stays off and loads nothing while no desktop is connected', async () => {
    useDesktopStore().reset()
    const { menu } = mountMenu()

    menu.vm.$emit('open')
    menu.vm.$emit('fill-test', admin)
    await flushPromises()

    expect(menu.props('disabled')).toBe(true)
    expect(desktopLogins).not.toHaveBeenCalled()
    expect(fillDesktopLogin).not.toHaveBeenCalled()
  })
})
