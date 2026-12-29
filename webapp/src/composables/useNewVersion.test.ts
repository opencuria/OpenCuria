import { enableAutoUnmount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { toast } from 'vue-sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { getServerVersion } from '@/services/instance.api'
import { serverReturns } from '@/services/socketEvents.fixtures'
import { mountComposable } from './composableHost.fixtures'
import { useNewVersion } from './useNewVersion'

vi.mock('vue-sonner', () => ({ toast: { info: vi.fn(), dismiss: vi.fn() } }))
vi.mock('@/services/instance.api', () => ({ getServerVersion: vi.fn() }))
vi.mock('@/services/socket', async () =>
  (await import('@/services/socketEvents.fixtures')).socketModule(),
)

const HOUR = 60 * 60 * 1000

function serverRuns(version: string): void {
  vi.mocked(getServerVersion).mockResolvedValue({ version, major: 1 })
}

async function reconnect(): Promise<void> {
  serverReturns()
  await flushPromises()
}

async function returnToTab(): Promise<void> {
  document.dispatchEvent(new Event('visibilitychange'))
  await flushPromises()
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  vi.stubEnv('VITE_OPENCURIA_VERSION', '1.4')
})
afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('useNewVersion', () => {
  it('asks only after a reconnect and tells a new version once', async () => {
    serverRuns('1.4')
    mountComposable(useNewVersion)
    expect(getServerVersion).not.toHaveBeenCalled()
    await reconnect()
    expect(getServerVersion).toHaveBeenCalledOnce()
    expect(toast.info).not.toHaveBeenCalled()

    serverRuns('1.5')
    await reconnect()
    // Dismissed or not: another restart of the same version says nothing new.
    await reconnect()
    expect(toast.info).toHaveBeenCalledExactlyOnceWith(
      'New version available',
      expect.objectContaining({
        id: 'new-version',
        duration: Infinity,
        position: 'top-center',
      }),
    )

    serverRuns('1.6')
    await reconnect()
    expect(toast.info).toHaveBeenCalledTimes(2)
  })

  it('reloads when the user asks and keeps the hint until the page is gone', async () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { reload })
    serverRuns('1.5')
    mountComposable(useNewVersion)
    await reconnect()
    expect(reload).not.toHaveBeenCalled()
    const options = vi.mocked(toast.info).mock.calls[0]?.[1]
    const action = options?.action as { label: string; onClick: (event: MouseEvent) => void }
    const click = new MouseEvent('click', { cancelable: true })
    action.onClick(click)
    expect(action.label).toBe('Reload')
    expect(reload).toHaveBeenCalledOnce()
    expect(click.defaultPrevented).toBe(true)
  })

  it('takes the hint back when the server returns to the version of the tab', async () => {
    serverRuns('1.5')
    mountComposable(useNewVersion)
    await reconnect()
    serverRuns('1.4')
    await reconnect()
    expect(toast.dismiss).toHaveBeenCalledExactlyOnceWith('new-version')
    serverRuns('1.5')
    await reconnect()
    expect(toast.info).toHaveBeenCalledTimes(2)
  })

  it('asks again on the next occasion when the server did not answer', async () => {
    vi.mocked(getServerVersion).mockRejectedValue(new Error('No answer'))
    mountComposable(useNewVersion)
    await reconnect()
    serverRuns('1.5')
    await reconnect()
    expect(toast.info).toHaveBeenCalledOnce()
  })

  it('looks once when a tab comes back after more than an hour', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    serverRuns('1.4')
    mountComposable(useNewVersion)
    vi.advanceTimersByTime(HOUR - 1)
    await returnToTab()
    expect(getServerVersion).not.toHaveBeenCalled()
    vi.advanceTimersByTime(2)
    await returnToTab()
    await returnToTab()
    expect(getServerVersion).toHaveBeenCalledOnce()
  })

  it.each([
    ['without a version', undefined, '1.5'],
    ['of a local checkout', '0.0-local', '1.5'],
    ['against a local server', '1.4', '0.0-local'],
  ])('never hints in a build %s', async (_name, own, server) => {
    vi.stubEnv('VITE_OPENCURIA_VERSION', own)
    serverRuns(server)
    mountComposable(useNewVersion)
    await reconnect()
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('stops with the signed-in layout', async () => {
    serverRuns('1.5')
    const { wrapper } = mountComposable(useNewVersion)
    wrapper.unmount()
    await reconnect()
    expect(getServerVersion).not.toHaveBeenCalled()
  })
})
