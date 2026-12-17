import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

import { STORED, readStored } from '@/lib/browserStorage'
import { useTheme } from '@/composables/useTheme'
import { isConnected } from '@/services/socket'
import { useAuthStore } from '@/stores/auth'
import { dropdownMenuStubs, menuItemStub } from '@/components/ui/stubs.fixtures'
import SidebarUserFooter from './SidebarUserFooter.vue'

vi.mock('@/services/socket', async () => ({ isConnected: (await import('vue')).ref(false) }))

const slot = { template: '<div><slot /></div>' }
const stubs = {
  ...dropdownMenuStubs,
  DropdownMenuItem: menuItemStub,
  SidebarMenu: slot,
  SidebarMenuItem: slot,
  SidebarMenuButton: slot,
}

function mountFooter() {
  return mount(SidebarUserFooter, { global: { stubs } })
}

function item(wrapper: ReturnType<typeof mountFooter>, label: string) {
  const found = wrapper.findAll('button').find((button) => button.text() === label)
  if (!found) throw new Error(`no item ${label}`)
  return found
}

beforeEach(() => {
  setActivePinia(createPinia())
  isConnected.value = false
  useTheme().setTheme('auto')
})

describe('SidebarUserFooter', () => {
  it('shows the account with its initial and the connection state', () => {
    useAuthStore().user = {
      id: 1,
      email: 'ada@example.test',
      first_name: '',
      last_name: '',
      is_instance_admin: false,
      has_password: true,
    }
    const offline = mountFooter()
    expect(offline.text()).toContain('ada@example.test')
    expect(offline.get('[data-slot="avatar-fallback"]').text()).toBe('A')
    expect(offline.get('[data-testid="live-dot"]').attributes('title')).toBe('Offline')
    isConnected.value = true
    expect(mountFooter().get('[data-testid="live-dot"]').attributes('title')).toBe('Live')
  })

  it('names the account by its full name once set', () => {
    useAuthStore().user = {
      id: 1,
      email: 'ada@example.test',
      first_name: 'Grace',
      last_name: ' Hopper ',
      is_instance_admin: false,
      has_password: true,
    }
    const wrapper = mountFooter()
    expect(wrapper.text()).toContain('Grace Hopper')
    expect(wrapper.text()).not.toContain('ada@example.test')
    expect(wrapper.get('[data-slot="avatar-fallback"]').text()).toBe('G')
  })

  it('falls back without a signed-in user', () => {
    const wrapper = mountFooter()
    expect(wrapper.get('[data-slot="avatar-fallback"]').text()).toBe('?')
    expect(wrapper.text()).toContain('—')
  })

  it('opens settings, logs out and switches the theme', async () => {
    const wrapper = mountFooter()
    await item(wrapper, 'Open settings').trigger('click')
    await item(wrapper, 'Log out').trigger('click')
    expect(wrapper.emitted('settings')).toHaveLength(1)
    expect(wrapper.emitted('logout')).toHaveLength(1)
    expect(item(wrapper, 'Auto').find('svg + span + svg').exists()).toBe(true)
    await item(wrapper, 'Dark').trigger('click')
    expect(readStored(STORED.theme)).toBe('dark')
    expect(item(wrapper, 'Dark').find('svg + span + svg').exists()).toBe(true)
    expect(item(wrapper, 'Auto').find('svg + span + svg').exists()).toBe(false)
    expect(document.documentElement.classList.contains('dark')).toBe(true)
  })
})
