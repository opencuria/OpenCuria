import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import WorkspaceSidePanel from './WorkspaceSidePanel.vue'
import { useSidePanelStore } from '@/stores/sidePanel'

const tabStubs = {
  WorkspaceTerminal: { template: '<div data-testid="stub-terminal" />', props: ['workspaceId'] },
  SidePanelDesktop: { template: '<div data-testid="stub-desktop" />', props: ['workspaceId'] },
  FileExplorerPanel: { template: '<div data-testid="stub-files" />', props: ['workspaceId'] },
  GitPanel: { template: '<div data-testid="side-panel-git" />', props: ['workspaceId'] },
}

function stubWideLayout(): void {
  Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true })
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('min-width: 1024px'),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
    onchange: null,
  }))
  HTMLElement.prototype.setPointerCapture = vi.fn()
  HTMLElement.prototype.releasePointerCapture = vi.fn()
  HTMLElement.prototype.hasPointerCapture = vi.fn(() => true)
}

function mountPanel() {
  return mount(WorkspaceSidePanel, {
    props: { workspaceId: 'ws-1' },
    global: { stubs: tabStubs },
  })
}

describe('WorkspaceSidePanel', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    stubWideLayout()
  })

  it('switches tabs via the tab bar', async () => {
    const store = useSidePanelStore()
    store.open('terminal')
    const wrapper = mountPanel()

    await wrapper.find('[data-testid="side-panel-tab-files"]').trigger('mousedown')
    expect(store.activeTab).toBe('files')
  })

  it('loads only the active tab module and keeps loaded tab instances alive', async () => {
    const store = useSidePanelStore()
    store.open('git')
    const wrapper = mountPanel()

    expect(wrapper.find('[data-testid="stub-files"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="stub-terminal"]').exists()).toBe(false)

    store.setTab('files')
    await flushPromises()
    const files = wrapper.find('[data-testid="stub-files"]')
    expect(files.exists()).toBe(true)
    expect(wrapper.find('[data-testid="stub-terminal"]').exists()).toBe(false)

    store.setTab('git')
    await nextTick()
    expect(files.exists()).toBe(true)
    expect(files.isVisible()).toBe(false)
  })
})
