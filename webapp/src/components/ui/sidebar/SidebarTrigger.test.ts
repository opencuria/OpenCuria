import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'

import SidebarTrigger from './SidebarTrigger.vue'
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

describe('SidebarTrigger', () => {
  it('toggles the sidebar', async () => {
    emulatePhone(false)
    const wrapper = mountInProvider('<SidebarTrigger class="mx-1" /><State />', {
      SidebarTrigger,
      State,
    })
    const trigger = wrapper.get('[data-slot="sidebar-trigger"]')
    expect(trigger.text()).toBe('Toggle Sidebar')
    expect(trigger.classes()).toContain('mx-1')
    await trigger.trigger('click')
    expect(wrapper.get('[data-testid="state"]').text()).toBe('collapsed')
    await trigger.trigger('click')
    expect(wrapper.get('[data-testid="state"]').text()).toBe('expanded')
  })
})
