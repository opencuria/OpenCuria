import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored } from '@/lib/browserStorage'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

import DesktopSurface from './DesktopSurface.vue'
import {
  closeDesktopViewer,
  desktopViewerSession,
  refreshDesktopViewer,
} from '@/stores/desktopViewer'
import { useDesktopStore } from '@/stores/desktop'
import { sidebarDesktopHost, modalDesktopHost } from '@/lib/desktopSurfaceHost'
import { activePointingWorkspace } from '@/services/voicePointing'
import { serverReturns, serverSends } from '@/services/socketEvents.fixtures'
import * as workspacesApi from '@/services/workspaces.api'
import { buildDesktopStatus } from '@opencuria/chat-core/desktopViewer.fixtures'
import { FakeResizeObserver } from '@/components/observers.fixtures'
import { present } from '@/components/queries.fixtures'

vi.mock('@/stores/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/stores/clipboard')>()),
  copyToClipboard: vi.fn(() => Promise.resolve(true)),
}))

vi.mock('@/services/workspaces.api', () => ({
  getDesktopStatus: vi.fn(),
  issueDesktopTicket: vi.fn(),
  startDesktop: vi.fn(),
  stopDesktop: vi.fn(),
  renewDesktop: vi.fn(),
  takeDesktopControl: vi.fn(),
  writeDesktopClipboard: vi.fn(),
  readDesktopClipboard: vi.fn(),
  copyDesktopSelectionDuringGesture: vi.fn(),
}))

vi.mock('@/services/config', () => ({
  getConfig: () => ({ apiBaseUrl: '', wsBaseUrl: '' }),
}))

vi.mock('@/services/socket', async () =>
  (await import('@/services/socketEvents.fixtures')).socketModule(),
)

const getDesktopStatus = vi.mocked(workspacesApi.getDesktopStatus)
const issueDesktopTicket = vi.mocked(workspacesApi.issueDesktopTicket)
const startDesktop = vi.mocked(workspacesApi.startDesktop)
const stopDesktop = vi.mocked(workspacesApi.stopDesktop)

const uiStubs = {
  Button: {
    template:
      '<button v-bind="$attrs" :title="title" @click="$emit(\'click\', $event)"><slot /></button>',
    props: ['title'],
    emits: ['click'],
  },
  LoadingSpinner: { template: '<div />' },
}

let sidebarHost: HTMLElement
let modalHost: HTMLElement
const wrappers: VueWrapper[] = []

function setHostRect(host: HTMLElement, rect: DOMRect): void {
  vi.spyOn(host, 'getBoundingClientRect').mockReturnValue(rect)
}

function mountSurface() {
  const wrapper = mount(DesktopSurface, {
    attachTo: document.body,
    props: { workspaceId: 'ws-1' },
    global: { stubs: uiStubs },
  })
  wrappers.push(wrapper)
  return wrapper
}

function connectionMessage(
  source: MessageEventSource | null,
  value: string,
  origin = window.location.origin,
) {
  window.dispatchEvent(
    new MessageEvent('message', {
      data: { action: 'connection_state', value },
      source,
      origin,
    }),
  )
}

describe('DesktopSurface', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    let tickets = 0
    issueDesktopTicket.mockImplementation(() =>
      Promise.resolve({
        ticket: `ticket-${String(++tickets)}`,
        expires_in: 60,
      }),
    )
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)

    document.body.innerHTML = ''
    sidebarHost = document.createElement('div')
    modalHost = document.createElement('div')
    document.body.append(sidebarHost, modalHost)
    setHostRect(sidebarHost, new DOMRect(10, 20, 320, 240))
    setHostRect(modalHost, new DOMRect(50, 60, 800, 450))
    sidebarDesktopHost.value = sidebarHost
    modalDesktopHost.value = modalHost

    getDesktopStatus.mockResolvedValue(
      buildDesktopStatus({
        active: true,
        proxy_url: '/ws/desktop/ws-1/',
      }),
    )
    startDesktop.mockResolvedValue({ task_id: 'task-1' })
    stopDesktop.mockResolvedValue({ task_id: 'task-2' })
  })

  afterEach(async () => {
    activePointingWorkspace.value = null
    while (wrappers.length) wrappers.pop()?.unmount()
    // The viewer session is module state shared across tests.
    await closeDesktopViewer('ws-1')
    desktopViewerSession('ws-1').status = null
    sidebarDesktopHost.value = null
    modalDesktopHost.value = null
    document.body.innerHTML = ''
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    })
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('keeps the desktop fully visible but read-only while computer use drives it', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    const iframe = present(document.querySelector('iframe'))
    connectionMessage(iframe.contentWindow, 'connected')
    await nextTick()
    iframe.focus()
    expect(document.activeElement).toBe(iframe)

    store.setComputerUseActive(true)
    await flushPromises()
    const shield = present(
      document.querySelector<HTMLElement>('[data-testid="desktop-surface-input-shield"]'),
    )
    // Nothing dims or covers the screen; the shield only takes its input,
    // including keys of a viewer that still had focus.
    expect(shield.className).not.toMatch(/\bbg-/)
    expect(shield.textContent).toBe('')
    expect(iframe.classList.contains('opacity-0')).toBe(false)
    expect(document.activeElement).toBe(shield)
    // Take control lives in the toolbars, not on the screen.
    expect(document.body.textContent).not.toContain('Take control')

    store.setComputerUseActive(false)
    await nextTick()
    expect(document.querySelector('[data-testid="desktop-surface-input-shield"]')).toBeNull()
  })

  it('requires KasmVNC connection status after iframe load', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')

    mountSurface()
    await nextTick()

    const iframe = present(document.querySelector('iframe'))
    expect(iframe.classList.contains('opacity-0')).toBe(true)
    iframe.dispatchEvent(new Event('load'))
    await nextTick()
    expect(document.querySelector('[data-testid="desktop-surface-loading"]')).toBeTruthy()

    connectionMessage(iframe.contentWindow, 'connected')
    await nextTick()
    expect(iframe.classList.contains('opacity-0')).toBe(false)
    expect(document.querySelector('[data-testid="desktop-surface-loading"]')).toBeNull()
  })

  it('ignores messages from the wrong origin or a different frame', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()

    const iframe = present(document.querySelector('iframe'))
    connectionMessage(iframe.contentWindow, 'connected', 'https://attacker.example')
    connectionMessage(window, 'connected')
    await nextTick()
    expect(iframe.classList.contains('opacity-0')).toBe(true)

    connectionMessage(iframe.contentWindow, 'connected')
    await nextTick()
    expect(iframe.classList.contains('opacity-0')).toBe(false)
  })

  it('ignores a delayed status from an older iframe generation', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    const oldFrame = present(document.querySelector('iframe'))

    store.bumpViewer()
    await nextTick()
    const currentFrame = present(document.querySelector('iframe'))
    expect(currentFrame).not.toBe(oldFrame)
    connectionMessage(oldFrame.contentWindow, 'connected')
    await nextTick()
    expect(currentFrame.classList.contains('opacity-0')).toBe(true)
  })

  it('renders visible Retry on disconnect and retries by bumping the viewer', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    const iframe = present(document.querySelector('iframe'))

    connectionMessage(iframe.contentWindow, 'disconnected')
    await nextTick()
    expect(document.querySelector('[data-testid="desktop-surface-retry"]')).toBeTruthy()
    expect(document.body.textContent).toContain('Reconnecting')

    present(
      document.querySelector<HTMLButtonElement>('[data-testid="desktop-surface-retry"]'),
    ).click()
    await flushPromises()
    expect(getDesktopStatus).toHaveBeenCalledWith(
      'ws-1',
      expect.any(String),
      expect.any(AbortSignal),
    )
    expect(store.viewerGeneration).toBe(1)
  })

  it('goes on trying while the desktop cannot be reached', async () => {
    vi.useFakeTimers()
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    connectionMessage(present(document.querySelector('iframe')).contentWindow, 'connected')
    issueDesktopTicket.mockRejectedValue(new Error('offline'))
    getDesktopStatus.mockRejectedValue(new Error('offline'))
    connectionMessage(present(document.querySelector('iframe')).contentWindow, 'disconnected')

    const text = () =>
      document.querySelector('[data-testid="desktop-surface-loading"]')?.textContent
    // Three quick attempts, each until it has clearly failed.
    await vi.advanceTimersByTimeAsync(1_000 + 2_000 + 4_000 + 3 * 15_000)
    expect(text()).toContain('The desktop cannot be reached. Trying again…')
    expect(store.isConnected).toBe(true)

    issueDesktopTicket.mockResolvedValue({ ticket: 'back', expires_in: 60 })
    getDesktopStatus.mockResolvedValue(
      buildDesktopStatus({ active: true, proxy_url: '/ws/desktop/ws-1/' }),
    )
    await vi.advanceTimersByTimeAsync(30_000)
    const iframe = present(document.querySelector('iframe'))
    expect(iframe.src).toContain('ticket=back')
    connectionMessage(iframe.contentWindow, 'connected')
    await nextTick()
    expect(text()).toBeUndefined()
  })

  it.each([
    ['server', serverReturns],
    [
      'runner',
      () => {
        serverSends('runner:online', { workspace_id: 'ws-2', runner_id: 'r' })
        expect(getDesktopStatus).not.toHaveBeenCalled()
        serverSends('runner:online', { workspace_id: 'ws-1', runner_id: 'r' })
      },
    ],
  ])('takes up a lost viewer as soon as the %s is back', async (_who, returns) => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    const iframe = present(document.querySelector('iframe'))
    connectionMessage(iframe.contentWindow, 'disconnected')
    getDesktopStatus.mockClear()

    returns()
    await flushPromises()
    expect(store.viewerGeneration).toBe(1)
    expect(present(document.querySelector('iframe'))).not.toBe(iframe)
  })

  it('leaves a viewer alone that outlived the interruption and asks for its state', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    const iframe = present(document.querySelector('iframe'))
    connectionMessage(iframe.contentWindow, 'connected')
    getDesktopStatus.mockClear()

    serverReturns()
    await flushPromises()
    expect(getDesktopStatus).toHaveBeenCalledOnce()
    expect(present(document.querySelector('iframe'))).toBe(iframe)
  })

  it('does not restart a stopped desktop when its viewer drops afterwards', async () => {
    vi.useFakeTimers()
    const store = useDesktopStore()
    getDesktopStatus.mockImplementation(() =>
      Promise.resolve(
        buildDesktopStatus({
          active: true,
          proxy_url: '/ws/desktop/ws-1/',
          viewer_held: true,
          viewer_lease_state: 'held',
          revision: desktopViewerSession('ws-1').revision,
          epoch: 'epoch-1',
        }),
      ),
    )
    mountSurface()
    store.open()
    await flushPromises()
    expect(startDesktop).toHaveBeenCalledOnce()
    connectionMessage(present(document.querySelector('iframe')).contentWindow, 'connected')
    await nextTick()

    // Stop is acknowledged before the runner tears down Xvnc, so the viewer
    // drops while the route is still published, then desktop:stopped lands.
    await closeDesktopViewer('ws-1')
    connectionMessage(present(document.querySelector('iframe')).contentWindow, 'disconnected')
    await nextTick()
    getDesktopStatus.mockImplementation(() =>
      Promise.resolve(
        buildDesktopStatus({
          viewer_lease_state: 'released',
          revision: desktopViewerSession('ws-1').revision,
          epoch: 'epoch-1',
        }),
      ),
    )
    await refreshDesktopViewer('ws-1')
    expect(store.isConnected).toBe(false)

    await vi.advanceTimersByTimeAsync(30_000)

    expect(startDesktop).toHaveBeenCalledOnce()
    expect(desktopViewerSession('ws-1').wanted).toBe(false)
  })

  it('does not stop a globally inherited session on unmount', async () => {
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')

    const wrapper = mountSurface()
    await flushPromises()
    wrapper.unmount()
    await flushPromises()

    expect(stopDesktop).not.toHaveBeenCalled()
  })

  it('opens every viewer with a fresh ticket and never an access token', async () => {
    writeStored(STORED.accessToken, 'secret-access-token')
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    store.setViewerIntent(1, 'held')
    await flushPromises()
    const iframe = present(document.querySelector('iframe'))
    expect(issueDesktopTicket).toHaveBeenLastCalledWith('ws-1')
    const first = new URL(iframe.src).searchParams
    expect(first.get('intent_revision')).toBe('1')
    const firstTicket = first.get('ticket')

    // Tickets are single-use: a remounted viewer must never reuse one.
    store.bumpViewer()
    await flushPromises()

    const replacement = present(document.querySelector('iframe'))
    expect(replacement).not.toBe(iframe)
    const params = new URL(replacement.src).searchParams
    expect(params.get('ticket')).toMatch(/^ticket-\d+$/)
    expect(params.get('ticket')).not.toBe(firstTicket)
    expect(params.get('intent_revision')).toBe('1')
    expect(params.has('token')).toBe(false)
    expect(params.has('path')).toBe(false)
    expect(replacement.src).not.toContain('secret-access-token')
  })

  it('drops a ticket that arrives after the viewer moved on', async () => {
    let release: (value: { ticket: string; expires_in: number }) => void = () => undefined
    issueDesktopTicket.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)))
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await nextTick()
    store.bumpViewer()
    await flushPromises()
    const current = present(document.querySelector('iframe')).src

    release({ ticket: 'stale-ticket', expires_in: 60 })
    await flushPromises()

    expect(present(document.querySelector('iframe')).src).toBe(current)
    expect(current).not.toContain('stale-ticket')
  })

  it('treats a failed ticket request as a lost viewer', async () => {
    issueDesktopTicket.mockRejectedValue(new Error('offline'))
    const store = useDesktopStore()
    store.setConnected('ws-1', '/ws/desktop/ws-1/')
    mountSurface()
    await flushPromises()

    expect(present(document.querySelector('iframe')).hasAttribute('src')).toBe(false)
    expect(
      document.querySelector('[data-testid="desktop-surface-loading"]')?.textContent,
    ).toContain('Desktop disconnected')
  })
})
