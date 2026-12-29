import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { h, type Component } from 'vue'
import { lazyComponent, lazyDialog, notifyOpenFailure } from './lazyComponent'

const notifications = vi.hoisted(() => ({ add: vi.fn(), error: vi.fn() }))
vi.mock('@/stores/notifications', () => ({ useNotificationStore: () => notifications }))

/** Safari's rejection when a lazily loaded module cannot be fetched. */
const loadFailure = new TypeError('Importing a module script failed.')

/** The component whose code loads. */
const Greeting = (props: { name: string }) =>
  h('p', { 'data-testid': 'greeting' }, `Hello ${props.name}`)

/** Mounts `component` in a host; errors Vue reports land in the returned handler. */
async function render(component: Component) {
  const errorHandler = vi.fn()
  const wrapper = mount(
    { render: () => h(component, { name: 'Ada' }) },
    { global: { config: { errorHandler } } },
  )
  await flushPromises()
  return { wrapper, errorHandler }
}

/** The page the test runs on, with a stub that records where Reload goes. */
function stubLocation(href: string) {
  const assign = vi.fn()
  vi.stubGlobal('location', { href, assign })
  return assign
}

beforeEach(() => {
  notifications.add.mockReset()
  notifications.error.mockReset()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('lazyComponent', () => {
  it('renders the component once its code loaded', async () => {
    const { wrapper, errorHandler } = await render(lazyComponent(() => Promise.resolve(Greeting)))

    expect(wrapper.get('[data-testid="greeting"]').text()).toBe('Hello Ada')
    expect(errorHandler).not.toHaveBeenCalled()
  })

  it('shows code that did not load in its place and reloads the page it names', async () => {
    let target = 'https://app.test/?settings=general'
    const { wrapper, errorHandler } = await render(
      lazyComponent(
        () => Promise.reject(loadFailure),
        () => target,
      ),
    )

    expect(wrapper.text()).toContain('Could not load this view')
    expect(wrapper.text()).toContain('Its code did not load. Check your connection and reload.')
    expect(errorHandler).toHaveBeenCalledWith(loadFailure, expect.anything(), expect.any(String))
    const assign = stubLocation('https://app.test/elsewhere')
    // The page is named when the user reloads, not when the failure showed.
    target = 'https://app.test/workspaces?settings=windows'
    await wrapper.get('[data-testid="lazy-load-reload"]').trigger('click')
    expect(assign).toHaveBeenCalledWith('https://app.test/workspaces?settings=windows')
    expect(notifications.add).not.toHaveBeenCalled()
  })

  it('reloads the current page by default and asks for a retry of other failures', async () => {
    const assign = stubLocation('https://app.test/workspaces/ws-1?tab=git')
    const { wrapper } = await render(lazyComponent(() => Promise.reject(new Error('boom'))))

    expect(wrapper.text()).toContain('Could not load this view')
    expect(wrapper.text()).toContain('Reload the page to try again.')
    await wrapper.get('[data-testid="lazy-load-reload"]').trigger('click')
    expect(assign).toHaveBeenCalledWith('https://app.test/workspaces/ws-1?tab=git')
  })
})

describe('lazyDialog', () => {
  it('renders the dialog once its code loaded', async () => {
    const { wrapper } = await render(lazyDialog(() => Promise.resolve(Greeting)))

    expect(wrapper.get('[data-testid="greeting"]').text()).toBe('Hello Ada')
    expect(notifications.add).not.toHaveBeenCalled()
    expect(notifications.error).not.toHaveBeenCalled()
  })

  it('offers to reload the page when the code of a dialog did not load', async () => {
    const assign = stubLocation('https://app.test/scheduled-tasks')
    const { wrapper, errorHandler } = await render(lazyDialog(() => Promise.reject(loadFailure)))

    expect(wrapper.text()).toBe('')
    expect(errorHandler).toHaveBeenCalledWith(loadFailure, expect.anything(), expect.any(String))
    expect(notifications.add).toHaveBeenCalledOnce()
    const [type, title, details] = notifications.add.mock.calls[0] ?? []
    expect([type, title, details?.message, details?.action?.label]).toEqual([
      'error',
      'Could not open the dialog',
      'Its code did not load. Check your connection and reload.',
      'Reload',
    ])
    details?.action?.onClick()
    expect(assign).toHaveBeenCalledWith('https://app.test/scheduled-tasks')
  })

  it('asks for a retry when a dialog fails for another reason', async () => {
    await render(lazyDialog(() => Promise.reject(new Error('boom'))))

    expect(notifications.error).toHaveBeenCalledWith(
      'Could not open the dialog',
      'Please try again.',
    )
    expect(notifications.add).not.toHaveBeenCalled()
  })
})

describe('notifyOpenFailure', () => {
  it.for([
    ['a thrown value', 'boom'],
    ['an error', new Error('boom')],
  ] as const)('asks for a retry after %s', ([, failure]) => {
    notifyOpenFailure('Could not open the page', failure, '/workspaces')

    expect(notifications.error).toHaveBeenCalledWith('Could not open the page', 'Please try again.')
    expect(notifications.add).not.toHaveBeenCalled()
  })
})
