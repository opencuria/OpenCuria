import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'

import Sidebar from './Sidebar.vue'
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

describe('Sidebar', () => {
  it('collapses off-canvas on a desktop', async () => {
    emulatePhone(false)
    const wrapper = mountInProvider(
      '<Sidebar side="right" variant="floating"><nav>Links</nav></Sidebar><Toggle />',
      { Sidebar, Toggle },
    )
    const sidebar = wrapper.get('[data-slot="sidebar"]')
    expect(sidebar.attributes()).toMatchObject({
      'data-state': 'expanded',
      'data-collapsible': '',
      'data-side': 'right',
      'data-variant': 'floating',
    })
    expect(wrapper.get('[data-slot="sidebar-inner"]').text()).toBe('Links')
    await wrapper.get('[data-testid="toggle"]').trigger('click')
    expect(sidebar.attributes('data-state')).toBe('collapsed')
    expect(sidebar.attributes('data-collapsible')).toBe('offcanvas')
  })

  it('renders a plain panel when it cannot collapse', () => {
    emulatePhone(false)
    const wrapper = mountInProvider('<Sidebar collapsible="none">Links</Sidebar>', { Sidebar })
    const sidebar = wrapper.get('[data-slot="sidebar"]')
    expect(sidebar.attributes('data-state')).toBeUndefined()
    expect(sidebar.text()).toBe('Links')
  })

  it('becomes a drawer on a phone that opens on toggle', async () => {
    emulatePhone(true)
    const wrapper = mountInProvider('<Sidebar><nav>Links</nav></Sidebar><Toggle />', {
      Sidebar,
      Toggle,
    })
    expect(document.querySelector('[data-mobile="true"]')).toBeNull()
    await wrapper.get('[data-testid="toggle"]').trigger('click')
    const drawer = document.querySelector('[data-mobile="true"]')
    expect(drawer?.textContent).toContain('Links')
  })
})
