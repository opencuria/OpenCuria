import { createPinia, setActivePinia } from 'pinia'
import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import SidebarBrandHeader from './SidebarBrandHeader.vue'
import { Sidebar, SidebarProvider } from '@/components/ui/sidebar'

const authStore = {
  organizations: [{ id: 'org-1', name: 'Acme', role: 'admin' }],
  activeOrganization: { id: 'org-1', name: 'Acme', role: 'admin' },
  activeOrganizationId: 'org-1',
}

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => authStore,
}))

vi.mock('vue-router', () => ({
  RouterLink: {
    name: 'RouterLink',
    template: '<a><slot /></a>',
  },
}))

const HeaderWrapper = defineComponent({
  props: {
    defaultOpen: {
      type: Boolean,
      default: true,
    },
  },
  components: { Sidebar, SidebarProvider, SidebarBrandHeader },
  template: `
    <SidebarProvider :default-open="defaultOpen">
      <Sidebar><SidebarBrandHeader /></Sidebar>
    </SidebarProvider>
  `,
})

function mountHeader(defaultOpen = true) {
  setActivePinia(createPinia())
  return mount(HeaderWrapper, {
    props: { defaultOpen },
    global: {
      stubs: {
        Tooltip: { template: '<div><slot /></div>' },
        TooltipContent: true,
        TooltipTrigger: { template: '<div><slot /></div>' },
        TooltipProvider: { template: '<div><slot /></div>' },
        DropdownMenu: { template: '<div><slot /></div>' },
        DropdownMenuTrigger: { template: '<div><slot /></div>' },
        DropdownMenuContent: { template: '<div><slot /></div>' },
        DropdownMenuItem: { template: '<button type="button"><slot /></button>' },
        DropdownMenuSeparator: true,
      },
    },
  })
}

describe('SidebarBrandHeader', () => {
  beforeEach(() => {
    authStore.organizations = [{ id: 'org-1', name: 'Acme', role: 'admin' }]
    authStore.activeOrganization = { id: 'org-1', name: 'Acme', role: 'admin' }
    authStore.activeOrganizationId = 'org-1'
  })

  it('expands the sidebar when the logo is clicked while collapsed', async () => {
    const wrapper = mountHeader(false)

    expect(wrapper.get('[data-slot="sidebar"]').attributes('data-state')).toBe('collapsed')

    await wrapper.get('svg[aria-label="OpenCuria"]').trigger('click')

    expect(wrapper.get('[data-slot="sidebar"]').attributes('data-state')).toBe('expanded')
  })
})
