import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'

import SidebarMenuButton from './SidebarMenuButton.vue'
import { emulatePhone, mountInProvider } from './sidebar.fixtures'
import { useSidebar } from './utils'

const Toggle = defineComponent({
  setup: () => useSidebar(),
  template: '<button data-testid="toggle" @click="toggleSidebar" />',
})

afterEach(() => {
  document.body.innerHTML = ''
  document.cookie = 'sidebar_state=; max-age=0; path=/'
})

describe('SidebarMenuButton', () => {
  it('renders a menu button with its size and active state', () => {
    emulatePhone(false)
    const wrapper = mountInProvider(
      '<SidebarMenuButton size="sm" is-active data-testid="item">Chats</SidebarMenuButton>',
      { SidebarMenuButton },
    )
    const button = wrapper.get('[data-testid="item"]')
    expect(button.element.tagName).toBe('BUTTON')
    expect(button.attributes('data-size')).toBe('sm')
    expect(button.attributes('data-active')).toBe('true')
    expect(button.text()).toBe('Chats')
  })

  it('shows its tooltip only while the desktop sidebar is collapsed', async () => {
    emulatePhone(false)
    const slot = { template: '<div><slot /></div>' }
    const stubs = {
      Tooltip: slot,
      TooltipTrigger: slot,
      TooltipContent: {
        props: ['hidden'],
        template: '<div data-testid="tip" :data-hidden="String(hidden)"><slot /></div>',
      },
    }
    const wrapper = mountInProvider(
      '<SidebarMenuButton tooltip="Chats">C</SidebarMenuButton><Toggle />',
      { SidebarMenuButton, Toggle },
      {},
      stubs,
    )
    const tip = wrapper.get('[data-testid="tip"]')
    expect(tip.text()).toBe('Chats')
    expect(tip.attributes('data-hidden')).toBe('true')
    await wrapper.get('[data-testid="toggle"]').trigger('click')
    expect(tip.attributes('data-hidden')).toBe('false')
  })

  it('never shows the tooltip on a phone', () => {
    emulatePhone(true)
    const slot = { template: '<div><slot /></div>' }
    const wrapper = mountInProvider(
      '<SidebarMenuButton tooltip="Chats">C</SidebarMenuButton>',
      { SidebarMenuButton },
      { defaultOpen: false },
      {
        Tooltip: slot,
        TooltipTrigger: slot,
        TooltipContent: {
          props: ['hidden'],
          template: '<div data-testid="tip" :data-hidden="String(hidden)" />',
        },
      },
    )
    expect(wrapper.get('[data-testid="tip"]').attributes('data-hidden')).toBe('true')
  })
})
