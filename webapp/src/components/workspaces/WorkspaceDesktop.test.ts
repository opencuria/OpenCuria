import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import WorkspaceDesktop from './WorkspaceDesktop.vue'
import { useDesktopStore } from '@/stores/desktop'
import { modalDesktopHost } from '@/lib/desktopSurfaceHost'
import {
  desktopViewerClientId,
  desktopViewerSession,
  retainDesktopViewer,
  acquireDesktopViewer,
} from '@/stores/desktopViewer'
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

const stopDesktop = vi.mocked(workspacesApi.stopDesktop)

const uiStubs = {
  Button: {
    template: '<button v-bind="$attrs" :title="title"><slot /></button>',
    props: ['title'],
  },
  LoadingSpinner: { template: '<div />' },
  Dialog: { template: '<div><slot /></div>', props: ['open'] },
  DialogContent: { template: '<div><slot /></div>' },
  DialogTitle: { template: '<span><slot /></span>' },
  DialogDescription: { template: '<span><slot /></span>' },
}

const wrappers: VueWrapper[] = []
const originalClipboard = navigator.clipboard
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
  vi.unstubAllGlobals()
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: originalClipboard,
  })
})

function mountDesktop() {
  const wrapper = mount(WorkspaceDesktop, {
    props: { workspaceId },
    global: { stubs: uiStubs },
  })
  wrappers.push(wrapper)
  return wrapper
}

describe('WorkspaceDesktop modal', () => {
  beforeEach(() => {
    workspaceId = `WorkspaceDesktop-${String(++index)}`
    setActivePinia(createPinia())
    vi.clearAllMocks()
    modalDesktopHost.value = null
    stopDesktop.mockResolvedValue({ task_id: 'task-2' })
  })

  it('closes the modal without stopping the session', async () => {
    const store = useDesktopStore()
    store.open()
    store.setConnected(workspaceId, `/ws/desktop/${workspaceId}/`)

    const wrapper = mountDesktop()
    await flushPromises()

    await wrapper.get('[data-testid="desktop-modal-close"]').trigger('click')
    await flushPromises()

    expect(store.isOpen).toBe(false)
    expect(stopDesktop).not.toHaveBeenCalled()
    expect(store.isConnected).toBe(true)
  })

  it('stops the session via the stop button', async () => {
    const store = useDesktopStore()
    store.open()
    store.setConnected(workspaceId, `/ws/desktop/${workspaceId}/`)
    const owner = {}
    retainDesktopViewer(workspaceId, owner)
    vi.mocked(workspacesApi.startDesktop).mockResolvedValue({ task_id: 'start' })
    vi.mocked(workspacesApi.getDesktopStatus).mockImplementation(() =>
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
    await acquireDesktopViewer(workspaceId)
    vi.mocked(workspacesApi.getDesktopStatus).mockResolvedValue(
      buildDesktopStatus({
        viewer_lease_state: 'released',
        revision: desktopViewerSession(workspaceId).revision,
        epoch: 'epoch',
      }),
    )

    const wrapper = mountDesktop()
    await flushPromises()

    await wrapper.get('[data-testid="desktop-modal-stop"]').trigger('click')
    await flushPromises()

    expect(stopDesktop).toHaveBeenCalledWith(workspaceId, intent())
    expect(store.isConnected).toBe(false)
  })

  it('takes control without stopping the agent and gives it back', async () => {
    const store = useDesktopStore()
    store.open()
    store.setConnected(workspaceId, `/ws/desktop/${workspaceId}/`)
    store.setComputerUseActive(true)
    vi.mocked(workspacesApi.takeDesktopControl).mockResolvedValue({
      user_control: true,
      own_control: true,
    })
    vi.mocked(workspacesApi.releaseDesktopControl).mockResolvedValue({
      user_control: false,
      own_control: false,
    })
    const wrapper = mountDesktop()

    expect(wrapper.get('[data-testid="desktop-modal-host"]').text()).toBe('')
    await wrapper.get('[data-testid="desktop-take-control"]').trigger('click')
    await flushPromises()

    expect(workspacesApi.takeDesktopControl).toHaveBeenCalledWith(workspaceId, store.viewerClientId)
    expect(store.computerUseActive).toBe(true)
    expect(store.agentDriving).toBe(false)
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(false)
    await wrapper.get('[data-testid="desktop-release-control"]').trigger('click')
    await flushPromises()

    expect(workspacesApi.releaseDesktopControl).toHaveBeenCalledWith(
      workspaceId,
      store.viewerClientId,
    )
    expect(store.agentDriving).toBe(true)
    expect(wrapper.find('[data-testid="desktop-take-control"]').exists()).toBe(true)
  })
})
