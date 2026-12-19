import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import {
  desktopViewerClientId,
  desktopViewerSession,
  refreshDesktopViewer,
} from '../stores/desktopViewer'
import { useDesktopStore } from '@/stores/desktop'
import * as api from '@/services/workspaces.api'
import {
  setupDesktopSessionTest,
  status,
  surface,
  teardownDesktopSessionTest,
} from './useDesktopSession.fixtures'
import { desktopNotifications } from './desktopSessionModules.fixtures'

/** How long a released viewer intent waits for a replacement (chat-core desktopViewer.ts). */
const RELEASE_GRACE_MS = 1_500

vi.mock('@/stores/clipboard', async () =>
  (await import('./desktopSessionModules.fixtures')).clipboardStoreModule(),
)
vi.mock('@/services/workspaces.api', async () =>
  (await import('./desktopSessionModules.fixtures')).workspacesApiModule(),
)
vi.mock('@/stores/notifications', async () =>
  (await import('./desktopSessionModules.fixtures')).notificationsStoreModule(),
)
const handlers = new Map<string, (data: { workspace_id: string }) => void>()
vi.mock('@/services/socket', () => ({
  onEvent: vi.fn((event: string, cb: (data: { workspace_id: string }) => void) => {
    handlers.set(event, cb)
    return () => handlers.delete(event)
  }),
}))
let count = 0
beforeEach(() => {
  setupDesktopSessionTest()
  handlers.clear()
})
afterEach(teardownDesktopSessionTest)

describe('per-tab desktop viewer intents', () => {
  it('uses one in-memory UUID and own status query, renews held intent', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    await session.startDesktop()
    expect(desktopViewerClientId).toMatch(/^[\da-f]{8}(-[\da-f]{4}){3}-[\da-f]{12}$/)
    expect(api.startDesktop).toHaveBeenCalledWith(
      id,
      {
        viewer_client_id: desktopViewerClientId,
        intent_revision: 1,
      },
      expect.any(AbortSignal),
    )
    expect(api.getDesktopStatus).toHaveBeenCalledWith(
      id,
      desktopViewerClientId,
      expect.any(AbortSignal),
    )
    expect(useDesktopStore().viewerOwned).toBe(true)
    await vi.advanceTimersByTimeAsync(45_000)
    expect(api.renewDesktop).toHaveBeenCalledWith(
      id,
      {
        viewer_client_id: desktopViewerClientId,
        intent_revision: 1,
      },
      expect.any(AbortSignal),
    )
  })

  it('refcounts later surfaces and sends only final release', async () => {
    const id = `viewer-${String(++count)}`
    const first = surface(id)
    await first.session.startDesktop()
    const second = surface(id)
    await second.session.startDesktop()
    expect(api.startDesktop).toHaveBeenCalledTimes(1)
    first.scope.stop()
    await flushPromises()
    expect(api.stopDesktop).not.toHaveBeenCalled()
    second.scope.stop()
    await flushPromises()
    expect(api.stopDesktop).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS)
    expect(api.stopDesktop).toHaveBeenCalledExactlyOnceWith(id, {
      viewer_client_id: desktopViewerClientId,
      intent_revision: 1,
    })
  })

  it('hands the intent to a surface remounted within the grace period', async () => {
    const id = `viewer-${String(++count)}`
    const first = surface(id)
    await first.session.startDesktop()
    first.scope.stop()
    await flushPromises()
    const second = surface(id)
    await second.session.startDesktop()
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS * 2)
    expect(api.stopDesktop).not.toHaveBeenCalled()
    expect(api.startDesktop).toHaveBeenCalledTimes(1)
    expect(desktopViewerSession(id).revision).toBe(1)
    expect(desktopViewerSession(id).wanted).toBe(true)
    expect(useDesktopStore().isConnected).toBe(true)
  })

  it.for([
    ['answered', null],
    ['refused', new Error('Workspace is currently stopping')],
  ] as const)(
    'withdraws the route once the last surface ended the intent (tombstone %s)',
    async ([, refusal]) => {
      const id = `viewer-${String(++count)}`
      const first = surface(id)
      await first.session.startDesktop()
      const store = useDesktopStore()
      expect(store.isConnected).toBe(true)
      if (refusal) vi.mocked(api.stopDesktop).mockRejectedValueOnce(refusal)
      first.scope.stop()
      await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS)
      expect(api.stopDesktop).toHaveBeenCalledOnce()
      expect(store.isConnected).toBe(false)
      expect(store.proxyUrl).toBeNull()
    },
  )

  it('stops immediately on explicit stop even while a release is deferred', async () => {
    const id = `viewer-${String(++count)}`
    const first = surface(id)
    await first.session.startDesktop()
    first.scope.stop()
    await flushPromises()
    expect(api.stopDesktop).not.toHaveBeenCalled()
    await first.session.stopDesktop()
    expect(api.stopDesktop).toHaveBeenCalledExactlyOnceWith(id, {
      viewer_client_id: desktopViewerClientId,
      intent_revision: 1,
    })
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS * 2)
    expect(api.stopDesktop).toHaveBeenCalledTimes(1)
  })

  it('tombstones after the grace period before a delayed start finishes and ignores late completion', async () => {
    const id = `viewer-${String(++count)}`
    let finish!: (value: { task_id: string }) => void
    vi.mocked(api.startDesktop).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    const first = surface(id)
    const pending = first.session.startDesktop()
    first.scope.stop()
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS)
    expect(api.stopDesktop).toHaveBeenCalledTimes(1)
    const second = surface(id)
    await second.session.startDesktop()
    expect(api.startDesktop).toHaveBeenLastCalledWith(
      id,
      {
        viewer_client_id: desktopViewerClientId,
        intent_revision: 2,
      },
      expect.any(AbortSignal),
    )
    finish({ task_id: 'old' })
    await pending
    expect(desktopViewerSession(id).revision).toBe(2)
    expect(desktopViewerSession(id).wanted).toBe(true)
  })

  it('never inherits membership from global active broadcasts or observer state', async () => {
    const id = `viewer-${String(++count)}`
    vi.mocked(api.getDesktopStatus).mockResolvedValue({
      ...status(id),
      viewer_lease_state: 'unknown',
      revision: 0,
    })
    const { session } = surface(id, true)
    session.setupSocketListeners()
    await session.startDesktop()
    handlers.get('desktop:started')?.({ workspace_id: id })
    await flushPromises()
    const store = useDesktopStore()
    expect(store.isConnected).toBe(true)
    expect(store.viewerOwned).toBe(false)
    expect(store.intentRevision).toBeNull()
    await vi.advanceTimersByTimeAsync(90_000)
    await session.stopDesktop()
    expect(api.startDesktop).not.toHaveBeenCalled()
    expect(api.stopDesktop).not.toHaveBeenCalled()
    expect(api.renewDesktop).not.toHaveBeenCalled()
  })

  it('follows desktop control from status, events and its own take and give back', async () => {
    const id = `viewer-${String(++count)}`
    vi.mocked(api.getDesktopStatus).mockResolvedValue({
      ...status(id),
      computer_use_active: true,
      user_control: true,
      own_control: false,
    })
    const { session } = surface(id, true)
    session.setupSocketListeners()
    await session.startDesktop()
    handlers.get('desktop:control')?.({ workspace_id: id })
    await flushPromises()
    const store = useDesktopStore()
    expect([store.userControl, store.ownControl, store.agentDriving]).toEqual([true, false, true])

    vi.mocked(api.takeDesktopControl).mockResolvedValue({ user_control: true, own_control: true })
    expect(await session.takeControl()).toBe(true)
    expect(api.takeDesktopControl).toHaveBeenCalledWith(id, desktopViewerClientId)
    expect(store.agentDriving).toBe(false)

    vi.mocked(api.releaseDesktopControl).mockRejectedValue(new Error('Viewer gone'))
    expect(await session.releaseControl()).toBe(false)
    expect(desktopNotifications.error).toHaveBeenCalledWith(
      'Could not give control back',
      'Viewer gone',
    )
  })

  it('reacquires higher revision after expiry and epoch change rather than renewing ended lease', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    await session.startDesktop()
    vi.mocked(api.getDesktopStatus).mockImplementationOnce(() =>
      Promise.resolve(status(id, 'expired')),
    )
    await refreshDesktopViewer(id)
    expect(desktopViewerSession(id).revision).toBe(2)
    vi.mocked(api.getDesktopStatus).mockImplementation(() =>
      Promise.resolve(status(id, 'held', 'epoch-2')),
    )
    await refreshDesktopViewer(id)
    expect(desktopViewerSession(id).revision).toBe(3)
    expect(api.renewDesktop).not.toHaveBeenCalled()
  })

  it('withdraws the old viewer while a replacement intent is still starting', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    await session.startDesktop()
    let finishStart!: (value: { task_id: string }) => void
    vi.mocked(api.startDesktop).mockReturnValueOnce(
      new Promise((resolve) => {
        finishStart = resolve
      }),
    )
    vi.mocked(api.getDesktopStatus).mockResolvedValueOnce(status(id, 'expired'))

    const recovery = refreshDesktopViewer(id)
    await flushPromises()

    expect(desktopViewerSession(id).revision).toBe(2)
    expect(useDesktopStore().isConnecting).toBe(true)
    expect(useDesktopStore().isConnected).toBe(false)

    finishStart({ task_id: 'replacement' })
    await recovery
    expect(useDesktopStore().isConnected).toBe(true)
    expect(useDesktopStore().viewerOwned).toBe(true)
  })

  it('does not renew reserved or globally held leases, retries observation on outage', async () => {
    const id = `viewer-${String(++count)}`
    vi.mocked(api.getDesktopStatus).mockImplementation(() =>
      Promise.resolve(status(id, 'reserved')),
    )
    const { session } = surface(id)
    await session.startDesktop()
    await vi.advanceTimersByTimeAsync(1_000)
    expect(api.renewDesktop).not.toHaveBeenCalled()
    vi.mocked(api.getDesktopStatus).mockRejectedValueOnce(new Error('offline'))
    await refreshDesktopViewer(id)
    expect(api.startDesktop).toHaveBeenCalledTimes(1)
    expect(desktopViewerSession(id).error).toBe('offline')
  })

  it('does not release an active desktop merely inherited from Pinia', async () => {
    const id = `viewer-${String(++count)}`
    useDesktopStore().setConnected(id, `/ws/desktop/${id}/`)
    const { scope } = surface(id)
    scope.stop()
    await flushPromises()
    expect(api.stopDesktop).not.toHaveBeenCalled()
  })

  it('ignores an old own-status response after a newer acquire', async () => {
    const id = `viewer-${String(++count)}`
    let resolveStatus!: (value: ReturnType<typeof status>) => void
    vi.mocked(api.getDesktopStatus).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveStatus = resolve
      }),
    )
    const { session } = surface(id)
    const first = session.startDesktop()
    await flushPromises()
    await session.stopDesktop()
    await session.startDesktop()
    resolveStatus({ ...status(id), revision: 1, viewer_lease_state: 'expired' })
    await first
    expect(desktopViewerSession(id).revision).toBe(2)
    expect(useDesktopStore().viewerOwned).toBe(true)
    expect(api.startDesktop).toHaveBeenCalledTimes(2)
  })

  it('retries a failed final tombstone with the same revision', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    await session.startDesktop()
    vi.mocked(api.stopDesktop).mockRejectedValueOnce(new Error('offline'))
    expect(await session.stopDesktop()).toBe(false)
    await vi.advanceTimersByTimeAsync(45_000)
    expect(api.stopDesktop).toHaveBeenCalledTimes(2)
    expect(api.stopDesktop).toHaveBeenLastCalledWith(id, {
      viewer_client_id: desktopViewerClientId,
      intent_revision: 1,
    })
    expect(api.startDesktop).toHaveBeenCalledTimes(1)
  })

  it('sends release after failed start and reports stop failure without claiming ownership', async () => {
    const id = `viewer-${String(++count)}`
    vi.mocked(api.startDesktop).mockRejectedValueOnce(new Error('permission denied'))
    const { session } = surface(id)
    await session.startDesktop()
    expect(session.error.value).toBe('permission denied')
    vi.mocked(api.stopDesktop).mockRejectedValueOnce(new Error('offline'))
    expect(await session.stopDesktop()).toBe(false)
    expect(useDesktopStore().viewerOwned).toBe(false)
    expect(api.stopDesktop).toHaveBeenCalledTimes(1)
  })
})

describe('viewer observation fencing and bounded startup', () => {
  it('waits for route readiness after the own lease is held without renewing every poll', async () => {
    const id = `viewer-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    vi.mocked(api.getDesktopStatus)
      .mockImplementationOnce(() =>
        Promise.resolve({
          ...status(id, 'held'),
          active: false,
          proxy_url: null,
          revision: desktopViewerSession(id).revision,
        }),
      )
      .mockImplementationOnce(() =>
        Promise.resolve({
          ...status(id, 'held'),
          revision: desktopViewerSession(id).revision,
        }),
      )
    const { session } = surface(id)

    await session.startDesktop()
    expect(desktopViewerSession(id).leaseState).toBe('held')
    expect(desktopViewerSession(id).connecting).toBe(true)
    expect(store.isConnected).toBe(false)
    expect(store.isConnecting).toBe(true)
    expect(api.renewDesktop).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1_000)

    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(desktopViewerSession(id).startupDeadline).toBe(0)
    expect(store.isConnected).toBe(true)
    expect(store.isConnecting).toBe(false)
    expect(api.getDesktopStatus).toHaveBeenCalledTimes(2)
    expect(api.renewDesktop).not.toHaveBeenCalled()
  })

  it('fails permanent missing route at deadline and permits an explicit retry', async () => {
    const id = `viewer-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    vi.mocked(api.getDesktopStatus).mockImplementation(() =>
      Promise.resolve({
        ...status(id, 'held'),
        active: false,
        proxy_url: null,
      }),
    )
    const { session } = surface(id)

    await session.startDesktop()
    expect(desktopViewerSession(id).connecting).toBe(true)
    expect(store.isConnected).toBe(false)
    await vi.advanceTimersByTimeAsync(30_000)

    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(session.error.value).toContain('could not be confirmed')
    expect(store.isConnecting).toBe(false)
    expect(store.isConnected).toBe(false)
    expect(desktopViewerSession(id).status?.active).toBe(false)

    vi.mocked(api.getDesktopStatus).mockImplementation(() => Promise.resolve(status(id, 'held')))
    await session.startDesktop()
    expect(api.startDesktop).toHaveBeenCalledTimes(2)
    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(store.isConnected).toBe(true)
    expect(session.error.value).toBeNull()
  })

  it('aborts a start POST that never settles and permits retry after request timeout', async () => {
    const id = `viewer-${String(++count)}`
    let firstStartSignal: AbortSignal | undefined
    vi.mocked(api.startDesktop)
      .mockImplementationOnce((_workspaceId, _intent, signal) => {
        firstStartSignal = signal
        return new Promise(() => undefined)
      })
      .mockResolvedValueOnce({ task_id: 'retry' })
    vi.mocked(api.getDesktopStatus).mockImplementation(() =>
      Promise.resolve({
        ...status(id, 'unknown'),
        active: false,
        proxy_url: null,
        revision: desktopViewerSession(id).revision,
      }),
    )
    const { session } = surface(id)

    const firstStart = session.startDesktop()
    await flushPromises()
    expect(api.startDesktop).toHaveBeenCalledOnce()
    await vi.advanceTimersByTimeAsync(10_000)
    await firstStart
    expect(firstStartSignal?.aborted).toBe(true)
    expect(desktopViewerSession(id).connecting).toBe(true)
    expect(desktopViewerSession(id).pending).toBeNull()
    expect(session.error.value).toBe('Desktop request timed out')

    // Retry before the outer startup deadline: the timed-out POST no longer
    // holds the session's single-flight promise.
    vi.mocked(api.getDesktopStatus).mockImplementation(() => Promise.resolve(status(id)))
    await session.startDesktop()
    expect(api.startDesktop).toHaveBeenCalledTimes(2)
    expect(api.startDesktop).toHaveBeenLastCalledWith(
      id,
      {
        viewer_client_id: desktopViewerClientId,
        intent_revision: 2,
      },
      expect.any(AbortSignal),
    )
    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(useDesktopStore().viewerOwned).toBe(true)
    void firstStart
  })

  it('re-observes a route that disappears after a lease became ready', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    const store = useDesktopStore()
    await session.startDesktop()
    vi.mocked(api.getDesktopStatus).mockResolvedValueOnce({
      ...status(id, 'held'),
      active: false,
      proxy_url: null,
    })

    await refreshDesktopViewer(id)
    expect(desktopViewerSession(id).connecting).toBe(true)
    expect(store.isConnected).toBe(false)
    expect(store.isConnecting).toBe(true)
    expect(desktopViewerSession(id).startupDeadline).toBeGreaterThan(Date.now())

    vi.mocked(api.getDesktopStatus).mockImplementation(() => Promise.resolve(status(id)))
    await vi.advanceTimersByTimeAsync(1_000)
    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(store.isConnected).toBe(true)
    expect(api.startDesktop).toHaveBeenCalledOnce()
  })

  it('observes after a start transport failure without duplicating the start', async () => {
    const id = `viewer-${String(++count)}`
    vi.mocked(api.startDesktop).mockRejectedValueOnce(new Error('connection reset'))
    vi.mocked(api.getDesktopStatus).mockImplementation(() => Promise.resolve(status(id)))
    const { session } = surface(id)

    await session.startDesktop()
    expect(session.error.value).toBe('connection reset')
    expect(api.getDesktopStatus).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(1_000)
    expect(api.getDesktopStatus).toHaveBeenCalledOnce()
    expect(api.startDesktop).toHaveBeenCalledOnce()
    expect(useDesktopStore().viewerOwned).toBe(true)
  })

  it('times out a hanging renew so manual reconnect settles and can retry', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    const store = useDesktopStore()
    await session.startDesktop()
    let renewSignal: AbortSignal | undefined
    vi.mocked(api.renewDesktop).mockImplementationOnce((_id, _intent, signal) => {
      renewSignal = signal
      return new Promise(() => undefined)
    })
    vi.mocked(api.getDesktopStatus).mockImplementation(() => Promise.resolve(status(id)))

    const reconnect = session.handleReconnect()
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10_000)
    await reconnect

    expect(renewSignal?.aborted).toBe(true)
    expect(api.getDesktopStatus).toHaveBeenCalledTimes(2)
    expect(store.viewerGeneration).toBe(1)

    await session.handleReconnect()
    expect(api.renewDesktop).toHaveBeenCalledTimes(2)
    expect(store.viewerGeneration).toBe(2)
  })

  it('keeps a manual reconnect single-flight and ignores status after release', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    const store = useDesktopStore()
    await session.startDesktop()
    let resolveStatus!: (value: ReturnType<typeof status>) => void
    vi.mocked(api.getDesktopStatus).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveStatus = resolve
      }),
    )

    const firstReconnect = session.handleReconnect()
    const secondReconnect = session.handleReconnect()
    expect(secondReconnect).toBe(firstReconnect)
    await flushPromises()
    expect(api.getDesktopStatus).toHaveBeenCalledTimes(2)
    expect(store.viewerGeneration).toBe(0)

    await session.stopDesktop()
    resolveStatus(status(id, 'held', 'stale-epoch'))
    await firstReconnect
    expect(store.viewerGeneration).toBe(0)
    expect(store.viewerOwned).toBe(false)
    expect(desktopViewerSession(id).wanted).toBe(false)
  })

  it('reconnect reacquires only a still-wanted intent once its route is gone', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    const store = useDesktopStore()
    await session.startDesktop()
    desktopViewerSession(id).status = { ...status(id), active: false, proxy_url: null }
    store.setDisconnected()

    await session.handleReconnect()
    expect(api.startDesktop).toHaveBeenCalledTimes(2)

    await session.stopDesktop()
    store.setDisconnected()
    await session.handleReconnect()

    expect(api.startDesktop).toHaveBeenCalledTimes(2)
    expect(desktopViewerSession(id).wanted).toBe(false)
  })

  it('does not restart after unmount while startup observation is pending', async () => {
    const id = `viewer-${String(++count)}`
    let resolveStatus!: (value: ReturnType<typeof status>) => void
    vi.mocked(api.getDesktopStatus).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveStatus = resolve
      }),
    )
    const { session, scope } = surface(id)
    const start = session.startDesktop()
    await flushPromises()
    scope.stop()
    await vi.advanceTimersByTimeAsync(RELEASE_GRACE_MS)
    resolveStatus(status(id, 'held'))
    await start
    await flushPromises()

    expect(api.startDesktop).toHaveBeenCalledOnce()
    expect(api.stopDesktop).toHaveBeenCalledOnce()
    expect(desktopViewerSession(id).wanted).toBe(false)
    expect(desktopViewerSession(id).leaseState).not.toBe('held')
  })

  it('retries reopen only after older closing intent is conclusively ended', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    await session.startDesktop()
    await session.stopDesktop()
    vi.mocked(api.getDesktopStatus).mockResolvedValueOnce({
      ...status(id, 'closing'),
      revision: 1,
    })
    await session.startDesktop()
    expect(api.startDesktop).toHaveBeenCalledTimes(2)
    expect(desktopViewerSession(id).revision).toBe(2)
    vi.mocked(api.getDesktopStatus).mockResolvedValueOnce({
      ...status(id, 'released'),
      revision: 1,
    })
    await refreshDesktopViewer(id)
    expect(api.startDesktop).toHaveBeenCalledTimes(3)
    expect(desktopViewerSession(id).revision).toBe(3)
    expect(desktopViewerSession(id).leaseState).toBe('held')
    expect(desktopViewerSession(id).connecting).toBe(false)
  })

  it('bounds asynchronous rejected start retries and unknown startup polling', async () => {
    const id = `viewer-${String(++count)}`
    const { session } = surface(id)
    vi.mocked(api.getDesktopStatus).mockResolvedValue({
      ...status(id, 'released'),
      revision: 0,
    })
    await session.startDesktop()
    expect(api.startDesktop).toHaveBeenCalledTimes(3)
    expect(desktopViewerSession(id).connecting).toBe(false)
    expect(desktopViewerSession(id).error).toContain('could not be confirmed')
    const other = `viewer-${String(++count)}`
    vi.mocked(api.getDesktopStatus).mockResolvedValue({
      ...status(other, 'unknown'),
      revision: 0,
    })
    await surface(other).session.startDesktop()
    await vi.advanceTimersByTimeAsync(31_000)
    expect(desktopViewerSession(other).connecting).toBe(false)
    expect(desktopViewerSession(other).timer).toBeNull()
    expect(desktopViewerSession(other).error).toContain('could not be confirmed')
  })

  it('ignores earlier same-revision state and epoch observations', async () => {
    const id = `viewer-${String(++count)}`
    await surface(id).session.startDesktop()
    let resolveOld!: (value: ReturnType<typeof status>) => void
    vi.mocked(api.getDesktopStatus).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveOld = resolve
      }),
    )
    const old = refreshDesktopViewer(id)
    await refreshDesktopViewer(id)
    resolveOld(status(id, 'expired', 'stale-epoch'))
    await old
    expect(desktopViewerSession(id).leaseState).toBe('held')
    expect(desktopViewerSession(id).epoch).toBe('epoch-1')
    expect(desktopViewerSession(id).revision).toBe(1)
    expect(api.startDesktop).toHaveBeenCalledTimes(1)
  })
})
