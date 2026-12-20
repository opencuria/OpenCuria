import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import SidePanelDesktop from './SidePanelDesktop.vue'
import { useDesktopStore } from '@/stores/desktop'
import { useNotificationStore } from '@/stores/notifications'
import { sidebarDesktopHost } from '@/lib/desktopSurfaceHost'
import { desktopViewerClientId, desktopViewerSession } from '@/stores/desktopViewer'
import type { VueWrapper } from '@vue/test-utils'
import * as workspacesApi from '@/services/workspaces.api'
import { buildDesktopStatus } from '@opencuria/chat-core/desktopViewer.fixtures'

vi.mock('@/services/workspaces.api', () => import('./desktopApi.fixtures'))

vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '', wsBaseUrl: '' }),
}))

vi.mock('@/services/socket', () => ({
  onEvent: vi.fn(() => () => undefined),
}))

const getDesktopStatus = vi.mocked(workspacesApi.getDesktopStatus)
const startDesktop = vi.mocked(workspacesApi.startDesktop)

const uiStubs = {
  Button: {
    template: '<button v-bind="$attrs" :title="title"><slot /></button>',
    props: ['title'],
  },
  LoadingSpinner: { template: '<div />' },
  DesktopLoginMenu: { name: 'DesktopLoginMenu', template: '<div />' },
}

const wrappers: VueWrapper[] = []
let workspaceId = ''
let index = 0
const intent = () => ({
  viewer_client_id: desktopViewerClientId,
  intent_revision: desktopViewerSession(workspaceId).revision,
})
afterEach(async () => {
  wrappers.splice(0).forEach((wrapper) => {
    wrapper.unmount()
  })
  await flushPromises()
  vi.useRealTimers()
})

function mountPanel() {
  const wrapper = mount(SidePanelDesktop, {
    props: { workspaceId },
    global: { stubs: uiStubs },
  })
  wrappers.push(wrapper)
  return wrapper
}

describe('SidePanelDesktop', () => {
  beforeEach(() => {
    workspaceId = `SidePanelDesktop-${String(++index)}`
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sidebarDesktopHost.value = null
    getDesktopStatus.mockImplementation(() =>
      Promise.resolve(
        buildDesktopStatus({
          active: true,
          proxy_url: `/ws/desktop/${workspaceId}/`,
          viewer_held: true,
          viewer_lease_state: 'held',
          revision: desktopViewerSession(workspaceId).revision,
          epoch: 'epoch',
        }),
      ),
    )
    vi.mocked(workspacesApi.stopDesktop).mockResolvedValue({ task_id: 'stop' })
    startDesktop.mockResolvedValue({ task_id: 'task-1' })
  })

  it('auto-starts the desktop session on mount', async () => {
    mountPanel()
    await flushPromises()

    expect(getDesktopStatus).toHaveBeenCalledWith(
      workspaceId,
      desktopViewerClientId,
      expect.any(AbortSignal),
    )
    expect(startDesktop).toHaveBeenCalledWith(workspaceId, intent(), expect.any(AbortSignal))
  })

  it('does not auto-start when already connected', async () => {
    const store = useDesktopStore()
    store.setConnected(workspaceId, `/ws/desktop/${workspaceId}/`)

    mountPanel()
    await flushPromises()

    expect(startDesktop).not.toHaveBeenCalled()
  })

  it('offers the login menu of the browser tab in its toolbar', () => {
    const wrapper = mountPanel()

    expect(wrapper.findComponent({ name: 'DesktopLoginMenu' }).exists()).toBe(true)
  })

  it('keeps the viewer and reports a toast when taking control fails', async () => {
    const store = useDesktopStore()
    store.setConnected(workspaceId, `/ws/desktop/${workspaceId}/`)
    store.setComputerUseActive(true)
    vi.mocked(workspacesApi.takeDesktopControl).mockRejectedValue(new Error('busy'))
    const notify = vi.spyOn(useNotificationStore(), 'error')
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.get('[data-testid="desktop-take-control"]').trigger('click')
    await flushPromises()

    expect(notify).toHaveBeenCalledWith('Could not take control', 'busy')
    expect(store.computerUseActive).toBe(true)
    expect(store.agentDriving).toBe(true)
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="side-panel-desktop-host"]').exists()).toBe(true)
  })
  // A workspace that stops and a runner that restarts both make the workspace
  // unusable for a while: every surface unmounts and the backend refuses the
  // deferred release with the reason.
  it.for([
    ['its workspace stopped', "Workspace 'ws' is currently stopping"],
    ['its runner restarted', "Runner 'runner-1' is offline"],
  ] as const)('starts a new intent when it returns after %s', async ([, refusal]) => {
    vi.useFakeTimers()
    mountPanel()
    await flushPromises()
    expect(startDesktop).toHaveBeenCalledOnce()
    // The panel unmounts and its deferred release is refused.
    vi.mocked(workspacesApi.stopDesktop).mockRejectedValueOnce(new Error(refusal))
    wrappers.pop()?.unmount()
    await vi.advanceTimersByTimeAsync(1_500)
    expect(workspacesApi.stopDesktop).toHaveBeenCalledOnce()

    // Usable again: the panel mounts anew.
    const wrapper = mountPanel()
    await flushPromises()

    expect(startDesktop).toHaveBeenLastCalledWith(
      workspaceId,
      { viewer_client_id: desktopViewerClientId, intent_revision: 2 },
      expect.any(AbortSignal),
    )
    expect(wrapper.text()).not.toContain(refusal)
    expect(wrapper.find('[data-testid="side-panel-desktop-host"]').exists()).toBe(true)
  })

  it('starts the new workspace rather than inheriting the old connecting flags', async () => {
    const store = useDesktopStore()
    store.setConnecting('previous-workspace')
    mountPanel()
    await flushPromises()
    expect(startDesktop).toHaveBeenCalledExactlyOnceWith(
      workspaceId,
      intent(),
      expect.any(AbortSignal),
    )
    expect(store.workspaceId).toBe(workspaceId)
    expect(store.viewerOwned).toBe(true)
  })
})
