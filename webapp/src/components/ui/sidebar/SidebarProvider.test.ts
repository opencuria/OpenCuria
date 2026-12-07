import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent } from 'vue'
import { mount } from '@vue/test-utils'

import SidebarProvider from './SidebarProvider.vue'
import { emulatePhone, mountInProvider } from './sidebar.fixtures'
import { useSidebar } from './utils'

const Probe = defineComponent({
  setup: () => useSidebar(),
  template: `<p data-testid="probe" :data-state="state" :data-open="String(open)"
    :data-mobile="String(openMobile)" @click="toggleSidebar" />`,
})

function probe(wrapper: ReturnType<typeof mountInProvider>) {
  return wrapper.get('[data-testid="probe"]')
}

afterEach(() => {
  document.body.innerHTML = ''
  document.cookie = 'sidebar_state=; max-age=0; path=/'
})

describe('SidebarProvider', () => {
  it('toggles the sidebar and remembers the choice in a cookie', async () => {
    emulatePhone(false)
    const wrapper = mountInProvider('<Probe />', { Probe })
    expect(probe(wrapper).attributes('data-state')).toBe('expanded')
    await probe(wrapper).trigger('click')
    expect(probe(wrapper).attributes('data-state')).toBe('collapsed')
    expect(document.cookie).toContain('sidebar_state=false')
    expect(wrapper.get('[data-slot="sidebar-wrapper"]').attributes('style')).toContain(
      '--sidebar-width: 16rem',
    )
  })

  it('toggles with Ctrl+B or Cmd+B only', async () => {
    emulatePhone(false)
    const wrapper = mountInProvider('<Probe />', { Probe }, { defaultOpen: false })
    expect(probe(wrapper).attributes('data-state')).toBe('collapsed')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'b' }))
    await wrapper.vm.$nextTick()
    expect(probe(wrapper).attributes('data-state')).toBe('collapsed')
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'b', metaKey: true }))
    await wrapper.vm.$nextTick()
    expect(probe(wrapper).attributes('data-state')).toBe('expanded')
  })

  it('opens the mobile drawer instead on a phone', async () => {
    emulatePhone(true)
    const wrapper = mountInProvider('<Probe />', { Probe })
    await probe(wrapper).trigger('click')
    expect(probe(wrapper).attributes('data-mobile')).toBe('true')
    expect(probe(wrapper).attributes('data-state')).toBe('expanded')
  })

  it('follows a bound open state', async () => {
    emulatePhone(false)
    const wrapper = mount(SidebarProvider, {
      props: {
        open: false,
        'onUpdate:open': (open: boolean) => wrapper.setProps({ open }),
      },
      slots: { default: Probe },
    })
    expect(wrapper.get('[data-testid="probe"]').attributes('data-open')).toBe('false')
    await wrapper.get('[data-testid="probe"]').trigger('click')
    expect(wrapper.props('open')).toBe(true)
    expect(wrapper.get('[data-testid="probe"]').attributes('data-open')).toBe('true')
  })
})
