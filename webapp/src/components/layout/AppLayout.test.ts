import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'

import { useEditorStore } from '@/stores/editor'
import AppLayout from './AppLayout.vue'

enableAutoUnmount(afterEach)

vi.mock('@/composables/useAttentionTabTitle', () => ({ useAttentionTabTitle: vi.fn() }))
vi.mock('@/composables/useNewVersion', () => ({ useNewVersion: vi.fn() }))

const Page = { template: '<p data-testid="page">page</p>' }
const slot = { template: '<div><slot /></div>' }
const stubs = {
  AppSidebar: true,
  SettingsSheetHost: true,
  ScheduledTaskDialogHost: true,
  WorkspaceDraftResumeHost: true,
  OpenCuriaLogo: true,
  SidebarProvider: slot,
  SidebarInset: slot,
  SidebarTrigger: true,
  Separator: true,
}

async function mountAt(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: Page, meta: { fullBleed: true } },
      { path: '/settings', name: 'settings', component: Page },
      { path: '/focus', name: 'focus', component: Page, meta: { hideTopBar: true } },
      { path: '/workspaces/:id', name: 'workspace-detail', component: Page },
    ],
  })
  await router.push(path)
  const wrapper = mount(AppLayout, { global: { plugins: [router], stubs } })
  await flushPromises()
  return wrapper
}

function beforeUnload(): Event {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event
}

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('AppLayout', () => {
  it('pads regular pages and shows the mobile top bar', async () => {
    const wrapper = await mountAt('/settings')
    expect(wrapper.find('header').exists()).toBe(true)
    expect(wrapper.get('main').classes()).toContain('overflow-y-auto')
    expect(wrapper.find('[data-testid="page"]').exists()).toBe(true)
  })

  it('runs chat pages full bleed and hides the top bar on request', async () => {
    expect((await mountAt('/')).get('main').classes()).toContain('p-0')
    expect((await mountAt('/workspaces/ws-1')).get('main').classes()).toContain('overflow-hidden')
    expect((await mountAt('/focus')).find('header').exists()).toBe(false)
  })

  it('asks before leaving with unsaved files only', async () => {
    const wrapper = await mountAt('/settings')
    expect(beforeUnload().defaultPrevented).toBe(false)
    const editor = useEditorStore()
    vi.spyOn(editor, 'hasUnsavedChanges', 'get').mockReturnValue(true)
    expect(beforeUnload().defaultPrevented).toBe(true)
    wrapper.unmount()
    expect(beforeUnload().defaultPrevented).toBe(false)
  })
})
