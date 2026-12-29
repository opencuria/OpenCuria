import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { VueWrapper } from '@vue/test-utils'

import SidePanelPreview from './SidePanelPreview.vue'
import { usePreviewsStore } from '@/stores/previews'
import { useProcessesStore } from '@/stores/processes'
import { useNotificationStore } from '@/stores/notifications'
import { makeProcess } from '@/stores/processes.fixtures'
import { openPreview, previewEntry } from '@/services/previews.api'
import { previewTestLogins } from '@/services/logins.api'
import { serverLeaves, serverReturns, serverSends } from '@/services/socketEvents.fixtures'
import { registerPointingPreview } from '@/services/voicePointing'
import { present } from '@/components/queries.fixtures'

vi.mock('@/services/previews.api', () => ({ openPreview: vi.fn(), previewEntry: vi.fn() }))
vi.mock('@/services/logins.api', () => ({ previewTestLogins: vi.fn() }))
vi.mock('@/services/socket', async () =>
  (await import('@/services/socketEvents.fixtures')).socketModule(),
)
vi.mock('@/services/voicePointing', () => ({ registerPointingPreview: vi.fn(() => vi.fn()) }))
vi.mock('vue-sonner', async () => (await import('@/stores/processes.fixtures')).sonnerModule)

const ORIGIN = 'https://k3x7.preview.test'
const stubs = {
  Button: {
    template: '<button v-bind="$attrs" :title="title" :disabled="disabled"><slot /></button>',
    props: ['title', 'disabled'],
  },
  Select: {
    template:
      '<select data-testid="app-select" @change="$emit(\'update:modelValue\', $event.target.value)"><slot /></select>',
  },
  SelectTrigger: { template: '<div><slot /></div>' },
  SelectValue: { template: '<span />' },
  SelectContent: { template: '<slot />' },
  SelectItem: { template: '<option :value="value"><slot /></option>', props: ['value'] },
  LoadingSpinner: { template: '<div data-testid="spinner" />' },
  LoginMenu: {
    name: 'LoginMenu',
    template: '<div data-testid="login-menu" />',
    props: ['origin', 'testLogins', 'loading', 'error', 'disabled'],
    emits: ['open', 'fill-test'],
  },
}

const wrappers: VueWrapper[] = []
afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => {
    wrapper.unmount()
  })
})

function mountPanel() {
  const wrapper = mount(SidePanelPreview, {
    props: { workspaceId: 'workspace-1' },
    global: { stubs },
    attachTo: document.body,
  })
  wrappers.push(wrapper)
  return wrapper
}

const pathField = (wrapper: VueWrapper) =>
  wrapper.find<HTMLInputElement>('[data-testid="side-panel-preview-page"]')

function shownPath(wrapper: VueWrapper): string {
  return pathField(wrapper).element.value
}

/** Type `path` into the toolbar and press Enter. */
async function openPath(wrapper: VueWrapper, path: string): Promise<void> {
  pathField(wrapper).element.focus()
  await pathField(wrapper).setValue(path)
  await pathField(wrapper).trigger('keydown', { key: 'Enter' })
}

/** A message the preview's bridge posts to the web app. */
function fromPreview(wrapper: VueWrapper, data: unknown, origin = ORIGIN): void {
  const source = wrapper.find('iframe').element.contentWindow
  window.dispatchEvent(new MessageEvent('message', { data, origin, source }))
}

describe('SidePanelPreview', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    vi.mocked(openPreview).mockImplementation((_ws, process) =>
      Promise.resolve({
        key: 'k3x7',
        url: `${ORIGIN}/`,
        workspace_id: 'workspace-1',
        process_id: 'p',
        process_name: process,
      }),
    )
    vi.mocked(previewEntry).mockImplementation((_key, path = '/') =>
      Promise.resolve({ url: `${ORIGIN}/__opencuria/auth?ticket=t&path=${path}`, expires_in: 60 }),
    )
  })

  it('asks for a web app when the workspace has none', () => {
    const wrapper = mountPanel()
    expect(wrapper.text()).toContain('No web app yet')
    expect(wrapper.find('iframe').exists()).toBe(false)
  })

  it('logs the iframe into the preview of the first web app and follows its pages', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'api', preview_url: null }),
      makeProcess({ id: 'p-2', name: 'web', preview_url: `${ORIGIN}/` }),
      makeProcess({ id: 'p-3', name: 'helper', kind: 'temp' }),
    ]
    const wrapper = mountPanel()
    await flushPromises()
    const iframe = wrapper.find('iframe')
    expect(openPreview).toHaveBeenCalledWith('workspace-1', 'web')
    expect(iframe.attributes('src')).toBe(`${ORIGIN}/__opencuria/auth?ticket=t&path=/`)
    expect(iframe.attributes('sandbox')).not.toContain('allow-top-navigation')
    expect(wrapper.findAll('option').map((option) => option.text())).toEqual(['api', 'web'])

    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/todos' }, 'https://evil.test')
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/')
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/todos' })
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/todos')

    await wrapper.find('[data-testid="side-panel-preview-reload"]').trigger('click')
    expect(wrapper.find('iframe').attributes('src')).toBe(`${ORIGIN}/todos`)
    expect(registerPointingPreview).toHaveBeenCalledWith('workspace-1', expect.any(Function))
    const surface = vi.mocked(registerPointingPreview).mock.calls[0]?.[1]()
    expect(surface).toMatchObject({ origin: ORIGIN, context: { name: 'web', url: `${ORIGIN}/` } })
  })

  it('hands the agent element to the bridge once the page is ready', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    const wrapper = mountPanel()
    await flushPromises()
    const target = present(wrapper.find('iframe').element.contentWindow)
    const post = vi.spyOn(target, 'postMessage').mockImplementation(() => undefined)
    usePreviewsStore().show('workspace-1', {
      process: 'web',
      selector: '#save',
      text: '',
      note: 'Here',
      path: '/settings',
    })
    await flushPromises()
    expect(post).not.toHaveBeenCalled()
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/' })
    await flushPromises()
    expect(post).toHaveBeenCalledWith(
      {
        type: 'opencuria:preview-show',
        process: 'web',
        selector: '#save',
        text: '',
        note: 'Here',
        path: '/settings',
      },
      ORIGIN,
    )
    const info = vi.spyOn(useNotificationStore(), 'info')
    fromPreview(wrapper, { type: 'opencuria:preview-shown', found: false })
    expect(info).toHaveBeenCalledWith('Not on this page', expect.any(String))
  })

  it('opens a new tab on the entry route of the current page', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const wrapper = mountPanel()
    await flushPromises()
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/todos' })
    await flushPromises()
    await wrapper.find('[data-testid="side-panel-preview-open"]').trigger('click')
    expect(open).toHaveBeenCalledWith('/preview/k3x7?path=%2Ftodos', '_blank', 'noopener')
  })

  it('follows the iframe into a port view of the preview', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    const wrapper = mountPanel()
    await flushPromises()
    const view = 'https://k3x7-8000.preview.test'
    const target = present(wrapper.find('iframe').element.contentWindow)
    const post = vi.spyOn(target, 'postMessage').mockImplementation(() => undefined)
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/admin/' }, view)
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/admin/')
    expect(wrapper.find('[data-testid="side-panel-preview-port"]').text()).toBe(':8000')
    // The agent's element goes to the view; recordings listen there too.
    usePreviewsStore().show('workspace-1', {
      process: 'web',
      selector: '#x',
      text: '',
      note: '',
      path: '',
    })
    await flushPromises()
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ selector: '#x' }), view)
    const surface = vi.mocked(registerPointingPreview).mock.calls[0]?.[1]()
    expect(surface?.origin).toBe(view)
    expect(surface?.accepts?.(view)).toBe(true)
    expect(surface?.accepts?.('https://evil.test')).toBe(false)
    await wrapper.find('[data-testid="side-panel-preview-open"]').trigger('click')
    expect(open).toHaveBeenCalledWith('/preview/k3x7-8000?path=%2Fadmin%2F', '_blank', 'noopener')
    await wrapper.find('[data-testid="side-panel-preview-reload"]').trigger('click')
    expect(wrapper.find('iframe').attributes('src')).toBe(`${view}/admin/`)
    // Back on the preview's pages.
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/' })
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/')
  })

  it('opens a typed path and stays there when the page has no bridge', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
      makeProcess({ id: 'p-2', name: 'other' }),
    ]
    const wrapper = mountPanel()
    await flushPromises()
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/' })
    await openPath(wrapper, '/api/health?full=1')
    const src = `${ORIGIN}/api/health?full=1`
    expect(wrapper.find('iframe').attributes('src')).toBe(src)
    expect(shownPath(wrapper)).toBe('/api/health?full=1')

    // JSON never reports itself: reloading and coming back keep the path.
    await wrapper.find('[data-testid="side-panel-preview-reload"]').trigger('click')
    expect(wrapper.find('iframe').attributes('src')).toBe(src)
    usePreviewsStore().select('workspace-1', 'other')
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/')
    usePreviewsStore().select('workspace-1', 'web')
    await flushPromises()
    expect(shownPath(wrapper)).toBe('/api/health?full=1')
  })

  it('opens a typed path on the port view the preview is on', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    const wrapper = mountPanel()
    await flushPromises()
    const view = 'https://k3x7-8000.preview.test'
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/admin/' }, view)
    await flushPromises()
    await openPath(wrapper, '/docs')
    expect(wrapper.find('iframe').attributes('src')).toBe(`${view}/docs`)
    expect(wrapper.find('[data-testid="side-panel-preview-port"]').text()).toBe(':8000')
  })

  const admin = {
    name: 'Admin',
    origin: 'http://localhost:5173',
    username: 'admin@example.com',
    password: 'admin',
    note: '',
  }
  const loginFiles = [
    { path: '/workspace/app/.opencuria/test-logins.json', logins: [admin], errors: [] },
  ]

  /** The panel on a preview whose bridge did not report a page yet. */
  async function mountWithLogins() {
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    vi.mocked(previewTestLogins).mockResolvedValue({ origin: admin.origin, files: loginFiles })
    const wrapper = mountPanel()
    await flushPromises()
    const target = present(wrapper.find('iframe').element.contentWindow)
    const post = vi.spyOn(target, 'postMessage').mockImplementation(() => undefined)
    return { wrapper, menu: wrapper.findComponent({ name: 'LoginMenu' }), post }
  }

  it("lists the test logins of the page's port and fills one through the bridge", async () => {
    const { wrapper, menu, post } = await mountWithLogins()

    // Before the bridge named the page's port there is nothing to look up.
    menu.vm.$emit('open')
    await flushPromises()
    expect(previewTestLogins).not.toHaveBeenCalled()
    expect(menu.props('origin')).toBeNull()

    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/login', port: 5173 })
    await flushPromises()
    menu.vm.$emit('open')
    await flushPromises()
    expect(previewTestLogins).toHaveBeenCalledWith('k3x7', 5173)
    expect(menu.props()).toMatchObject({ origin: admin.origin, testLogins: loginFiles, error: '' })

    menu.vm.$emit('fill-test', admin)
    expect(post).toHaveBeenCalledWith(
      { type: 'opencuria:preview-fill-login', username: 'admin@example.com', password: 'admin' },
      ORIGIN,
    )
  })

  it("reports the bridge's fills and failed lookups", async () => {
    const { wrapper, menu } = await mountWithLogins()
    const success = vi.spyOn(useNotificationStore(), 'success')
    const info = vi.spyOn(useNotificationStore(), 'info')

    fromPreview(wrapper, { type: 'opencuria:preview-login-filled', filled: ['username'] })
    fromPreview(wrapper, { type: 'opencuria:preview-login-filled', filled: [] })
    fromPreview(wrapper, { type: 'opencuria:preview-page', url: '/login', port: 5173 })
    await flushPromises()
    vi.mocked(previewTestLogins).mockRejectedValueOnce(new Error('The workspace did not answer'))
    menu.vm.$emit('open')
    await flushPromises()

    expect(success).toHaveBeenCalledWith('Login filled', expect.any(String))
    expect(info).toHaveBeenCalledWith('No login form', expect.any(String))
    expect(menu.props('error')).toBe('The workspace did not answer')
  })

  it('offers a retry when the preview cannot open', async () => {
    useProcessesStore().processesByWorkspace['workspace-1'] = [makeProcess({ name: 'web' })]
    vi.mocked(openPreview).mockRejectedValueOnce(new Error('Web previews are not set up.'))
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.text()).toContain('Web previews are not set up.')
    await wrapper
      .findAll('button')
      .find((button) => button.text() === 'Retry')
      ?.trigger('click')
    await flushPromises()
    expect(wrapper.find('iframe').exists()).toBe(true)
  })
})

describe('SidePanelPreview after an interruption', () => {
  const PING = { type: 'opencuria:preview-ping' }

  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
    vi.clearAllMocks()
    useProcessesStore().processesByWorkspace['workspace-1'] = [
      makeProcess({ name: 'web', preview_url: `${ORIGIN}/` }),
    ]
    vi.mocked(openPreview).mockResolvedValue({
      key: 'k3x7',
      url: `${ORIGIN}/`,
      workspace_id: 'workspace-1',
      process_id: 'p',
      process_name: 'web',
    })
    let entries = 0
    vi.mocked(previewEntry).mockImplementation((_key, path = '/') =>
      Promise.resolve({ url: `${ORIGIN}${path}#entry-${String(++entries)}`, expires_in: 60 }),
    )
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  async function mountPage(url: string, origin = ORIGIN) {
    const wrapper = mountPanel()
    await flushPromises()
    const iframe = wrapper.get('iframe').element
    const posted = vi.spyOn(present(iframe.contentWindow), 'postMessage')
    const reports = (at = origin) => {
      fromPreview(wrapper, { type: 'opencuria:preview-page', url, port: 3000 }, at)
    }
    reports()
    await flushPromises()
    return { wrapper, iframe, posted, reports }
  }

  it.each([
    ['server', serverReturns],
    [
      'runner',
      () => {
        serverSends('runner:online', { workspace_id: 'workspace-1', runner_id: 'r' })
      },
    ],
  ])('leaves a page that answers when the %s is back', async (_who, returns) => {
    const { wrapper, iframe, posted, reports } = await mountPage('/todos')
    returns()
    expect(posted).toHaveBeenCalledExactlyOnceWith(PING, ORIGIN)
    reports()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(wrapper.get('iframe').element).toBe(iframe)
    expect(previewEntry).toHaveBeenCalledOnce()
  })

  it('says that the server is away until the page answers', async () => {
    const { wrapper, reports } = await mountPage('/todos')
    serverLeaves()
    await vi.advanceTimersByTimeAsync(999)
    expect(wrapper.text()).not.toContain('Reconnecting…')
    await vi.advanceTimersByTimeAsync(1)
    expect(wrapper.text()).toContain('Reconnecting…')

    serverReturns()
    await flushPromises()
    expect(wrapper.text()).toContain('Reconnecting…')
    reports()
    await flushPromises()
    expect(wrapper.text()).not.toContain('Reconnecting…')
  })

  it('says so too when the panel is opened meanwhile', async () => {
    const { wrapper } = await mountPage('/todos')
    wrapper.unmount()
    serverLeaves()
    const reopened = mountPanel()
    await vi.advanceTimersByTimeAsync(1_000)
    expect(reopened.text()).toContain('Reconnecting…')
    serverReturns()
    await vi.advanceTimersByTimeAsync(3_000)
    expect(reopened.text()).not.toContain('Reconnecting…')
  })

  it('goes on without a word once a page that says nothing loads again', async () => {
    const { wrapper } = await mountPage('/todos')
    serverLeaves()
    await vi.advanceTimersByTimeAsync(5_000)
    serverReturns()
    await vi.advanceTimersByTimeAsync(3_000)
    expect(wrapper.get('iframe').attributes('src')).toBe(`${ORIGIN}/todos#entry-2`)
    expect(wrapper.text()).not.toContain('Reconnecting…')
  })

  it('does not mind the runner of another workspace', async () => {
    const { posted } = await mountPage('/todos')
    serverSends('runner:online', { workspace_id: 'workspace-2', runner_id: 'r' })
    expect(posted).not.toHaveBeenCalled()
  })

  it('loads a page again that broke meanwhile', async () => {
    const { wrapper, iframe } = await mountPage('/todos')
    serverReturns()
    await vi.advanceTimersByTimeAsync(2_999)
    expect(wrapper.get('iframe').element).toBe(iframe)
    await vi.advanceTimersByTimeAsync(1)
    expect(wrapper.get('iframe').attributes('src')).toBe(`${ORIGIN}/todos#entry-2`)
  })

  it('loads a broken page of a port view on its own origin', async () => {
    const { wrapper } = await mountPage('/docs', 'https://k3x7-8080.preview.test')
    serverReturns()
    await vi.advanceTimersByTimeAsync(3_000)
    expect(wrapper.get('iframe').attributes('src')).toBe('https://k3x7-8080.preview.test/docs')
  })

  it('opens a preview that could not be opened', async () => {
    vi.mocked(openPreview).mockRejectedValueOnce(new Error('Failed to fetch'))
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.text()).toContain('Failed to fetch')
    serverReturns()
    await flushPromises()
    expect(wrapper.get('iframe').attributes('src')).toBe(`${ORIGIN}/#entry-1`)
  })

  it('is over with the panel', async () => {
    const { wrapper } = await mountPage('/todos')
    serverReturns()
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(3_000)
    serverReturns()
    expect(previewEntry).toHaveBeenCalledOnce()
  })
})
