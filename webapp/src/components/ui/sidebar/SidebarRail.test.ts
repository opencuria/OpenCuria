import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'

import SidebarRail from './SidebarRail.vue'
import { emulatePhone, mountInProvider } from './sidebar.fixtures'
import { useSidebar } from './utils'

const State = defineComponent({
  setup: () => useSidebar(),
  template: '<p data-testid="state">{{ state }}</p>',
})

afterEach(() => {
  document.body.innerHTML = ''
  document.cookie = 'sidebar_state=; max-age=0; path=/'
})

describe('SidebarRail', () => {
  it('toggles the sidebar from its edge without taking keyboard focus', async () => {
    emulatePhone(false)
    const wrapper = mountInProvider('<SidebarRail /><State />', { SidebarRail, State })
    const rail = wrapper.get('[data-slot="sidebar-rail"]')
    expect(rail.attributes('tabindex')).toBe('-1')
    expect(rail.attributes('aria-label')).toBe('Toggle Sidebar')
    await rail.trigger('click')
    expect(wrapper.get('[data-testid="state"]').text()).toBe('collapsed')
  })
})
