import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { useDesktopStore } from '@/stores/desktop'
import * as api from '@/services/workspaces.api'
import { copyToClipboard } from '@/stores/clipboard'
import {
  clipboardCopyCalls,
  setupDesktopSessionTest,
  stubExecCommand,
  stubNavigatorClipboard,
  surface,
  teardownDesktopSessionTest,
} from './useDesktopSession.fixtures'

const notificationMocks = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))

vi.mock('@/stores/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/stores/clipboard')>()),
  copyToClipboard: vi.fn(),
}))
vi.mock('@/services/workspaces.api', () => ({
  getDesktopStatus: vi.fn(),
  startDesktop: vi.fn(),
  stopDesktop: vi.fn(),
  renewDesktop: vi.fn(),
  takeDesktopControl: vi.fn(),
  writeDesktopClipboard: vi.fn(),
  readDesktopClipboard: vi.fn(),
  copyDesktopSelectionDuringGesture: vi.fn(),
}))
vi.mock('@/stores/notifications', () => ({
  useNotificationStore: () => notificationMocks,
}))
vi.mock('@/services/socket', () => ({ onEvent: vi.fn(() => () => undefined) }))
let count = 0
beforeEach(() => {
  setupDesktopSessionTest()
  notificationMocks.success.mockReset()
  notificationMocks.error.mockReset()
})
afterEach(teardownDesktopSessionTest)

describe('VM clipboard copying', () => {
  it('does not load or copy while busy or computer-use controls the desktop', async () => {
    const id = `viewer-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    store.setComputerUseActive(true)
    const { session } = surface(id)

    expect(await session.copyFromVmClipboard()).toBe(false)
    expect(copyToClipboard).not.toHaveBeenCalled()
    expect(api.readDesktopClipboard).not.toHaveBeenCalled()

    store.setComputerUseActive(false)
    let resolveCopy!: (value: boolean) => void
    vi.mocked(copyToClipboard).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveCopy = resolve
      }),
    )
    const pending = session.copyFromVmClipboard()
    expect(session.clipboardBusy.value).toBe(true)
    expect(await session.copyFromVmClipboard()).toBe(false)
    resolveCopy(true)
    expect(await pending).toBe(true)
    expect(session.clipboardBusy.value).toBe(false)
  })

  it('rejects in-flight VM data if the workspace changes or the session is disposed', async () => {
    const id = `viewer-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    const first = surface(id)
    let resolveFirst!: (value: { text: string }) => void
    vi.mocked(api.readDesktopClipboard).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveFirst = resolve
      }),
    )
    const firstPending = first.session.copyFromVmClipboard()
    const firstContent = clipboardCopyCalls()[0]?.[0]
    if (typeof firstContent !== 'function') throw new Error('Expected lazy clipboard loader')
    const staleWorkspaceLoad = firstContent()
    await flushPromises()
    first.workspaceId.value = `${id}-next`
    resolveFirst({ text: 'stale workspace data' })
    await expect(staleWorkspaceLoad).rejects.toThrow('no longer current')
    await firstPending

    const otherId = `${id}-disposed`
    store.setConnected(otherId, `/ws/desktop/${otherId}/`)
    const second = surface(otherId)
    let resolveSecond!: (value: { text: string }) => void
    vi.mocked(api.readDesktopClipboard).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSecond = resolve
      }),
    )
    const secondPending = second.session.copyFromVmClipboard()
    const secondContent = clipboardCopyCalls()[1]?.[0]
    if (typeof secondContent !== 'function') throw new Error('Expected lazy clipboard loader')
    const disposedLoad = secondContent()
    await flushPromises()
    second.scope.stop()
    resolveSecond({ text: 'disposed session data' })
    await expect(disposedLoad).rejects.toThrow('no longer current')
    await secondPending
  })

  it('keeps fetch failures generic and lets the shared clipboard helper handle them', async () => {
    const id = `viewer-${String(++count)}`
    useDesktopStore().setConnected(id, `/ws/desktop/${id}/`)
    const { session } = surface(id)
    vi.mocked(api.readDesktopClipboard).mockRejectedValue(new Error('secret network detail'))
    const pending = session.copyFromVmClipboard()
    const content = clipboardCopyCalls()[0]?.[0]
    if (typeof content !== 'function') throw new Error('Expected lazy clipboard loader')

    await expect(content()).rejects.toThrow('Unable to load VM clipboard')
    expect(await pending).toBe(true)
  })
})

describe('synchronous desktop selection copying', () => {
  function connectedSurface() {
    const id = `selection-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    return { id, store, ...surface(id) }
  }

  it('performs the HTTP selection request and execCommand synchronously in order', () => {
    const { id, session } = connectedSurface()
    const order: string[] = []
    const { exec, setData } = stubExecCommand(order)
    const context = window
    vi.mocked(api.copyDesktopSelectionDuringGesture).mockImplementationOnce(
      (workspaceId, frame, shift) => {
        order.push('selection-request')
        expect(workspaceId).toBe(id)
        expect(frame).toBe(context)
        expect(shift).toBe(true)
        return 'Selection ✓ — 東京'
      },
    )

    const result = session.copySelectionDuringGesture(context, true)

    expect(result).toBe(true)
    expect(result).not.toBeInstanceOf(Promise)
    expect(order).toEqual(['selection-request', 'execCommand'])
    expect(api.copyDesktopSelectionDuringGesture).toHaveBeenCalledExactlyOnceWith(id, context, true)
    expect(exec).toHaveBeenCalledExactlyOnceWith('copy')
    expect(setData).toHaveBeenCalledExactlyOnceWith('text/plain', 'Selection ✓ — 東京')
    expect(session.clipboardBusy.value).toBe(false)
    expect(copyToClipboard).not.toHaveBeenCalled()
    expect(api.readDesktopClipboard).not.toHaveBeenCalled()
  })

  it('never copies stale or cached clipboard content when the synchronous request fails', () => {
    const { session } = connectedSurface()
    const { exec, setData } = stubExecCommand()
    vi.mocked(api.copyDesktopSelectionDuringGesture).mockImplementationOnce(() => {
      throw new Error('secret backend details')
    })

    expect(session.copySelectionDuringGesture(window)).toBe(false)
    expect(exec).not.toHaveBeenCalled()
    expect(setData).not.toHaveBeenCalled()
    expect(notificationMocks.error).toHaveBeenCalledExactlyOnceWith(
      'Copy failed',
      'Unable to copy the desktop selection. Try again.',
    )
    expect(notificationMocks.error.mock.calls.flat().join(' ')).not.toContain('secret backend')
    expect(copyToClipboard).not.toHaveBeenCalled()
  })

  it('excludes busy, read-only, disposed and changed-workspace surfaces', () => {
    const { store, session, scope } = connectedSurface()
    const { exec } = stubExecCommand()

    session.clipboardBusy.value = true
    expect(session.copySelectionDuringGesture(window)).toBe(false)
    session.clipboardBusy.value = false
    store.setComputerUseActive(true)
    expect(session.copySelectionDuringGesture(window)).toBe(false)
    store.setComputerUseActive(false)
    expect(api.copyDesktopSelectionDuringGesture).not.toHaveBeenCalled()

    scope.stop()
    expect(session.copySelectionDuringGesture(window)).toBe(false)
    expect(api.copyDesktopSelectionDuringGesture).not.toHaveBeenCalled()
    expect(exec).not.toHaveBeenCalled()

    // A workspace switch makes the previous selection stale before it can
    // reach the local clipboard, even if the synchronous transport returns.
    const switched = connectedSurface()
    vi.mocked(api.copyDesktopSelectionDuringGesture).mockImplementationOnce(() => {
      switched.workspaceId.value = `${switched.id}-next`
      return 'must not be copied after a workspace switch'
    })
    expect(switched.session.copySelectionDuringGesture(window)).toBe(false)
    expect(api.copyDesktopSelectionDuringGesture).toHaveBeenCalledExactlyOnceWith(
      switched.id,
      window,
      false,
    )
    expect(exec).not.toHaveBeenCalled()
  })
})

describe('VM clipboard pasting', () => {
  it.each(['héllo 世界\nsecond line', ''])(
    'writes supplied native paste text exactly without reading the browser clipboard or toasting (%s)',
    async (text) => {
      const id = `viewer-${String(++count)}`
      const store = useDesktopStore()
      store.setConnected(id, `/ws/desktop/${id}/`)
      const { session } = surface(id)
      const readText = vi.fn(() => Promise.resolve('must not be read'))
      stubNavigatorClipboard({ readText })
      vi.mocked(api.writeDesktopClipboard).mockResolvedValue({ text: '' })

      expect(await session.pasteToVmClipboard(text)).toBe(true)
      expect(readText).not.toHaveBeenCalled()
      expect(api.writeDesktopClipboard).toHaveBeenCalledExactlyOnceWith(id, text)
      expect(notificationMocks.success).not.toHaveBeenCalled()
      expect(notificationMocks.error).not.toHaveBeenCalled()
    },
  )

  it('reports a generic write failure without exposing backend error details', async () => {
    const id = `viewer-${String(++count)}`
    useDesktopStore().setConnected(id, `/ws/desktop/${id}/`)
    const { session } = surface(id)
    stubNavigatorClipboard({ readText: vi.fn().mockResolvedValue('local text') })
    vi.mocked(api.writeDesktopClipboard).mockRejectedValueOnce(
      new Error('sensitive server response'),
    )

    expect(await session.pasteToVmClipboard()).toBe(false)
    expect(notificationMocks.error).toHaveBeenCalledExactlyOnceWith(
      'Paste failed',
      'Unable to write to the VM clipboard. Please try again.',
    )
    expect(notificationMocks.error.mock.calls.flat().join(' ')).not.toContain(
      'sensitive server response',
    )
  })

  it('does not write or report stale browser reads after a workspace switch or disposal', async () => {
    const id = `viewer-${String(++count)}`
    useDesktopStore().setConnected(id, `/ws/desktop/${id}/`)
    const switched = surface(id)
    let resolveRead!: (value: string) => void
    stubNavigatorClipboard({ readText: () => new Promise((resolve) => (resolveRead = resolve)) })
    const switchedPaste = switched.session.pasteToVmClipboard()
    switched.workspaceId.value = `${id}-next`
    resolveRead('stale text')
    expect(await switchedPaste).toBe(false)

    const secondId = `${id}-dispose`
    useDesktopStore().setConnected(secondId, `/ws/desktop/${secondId}/`)
    const disposed = surface(secondId)
    let resolveDisposedRead!: (value: string) => void
    stubNavigatorClipboard({
      readText: () => new Promise((resolve) => (resolveDisposedRead = resolve)),
    })
    const disposedPaste = disposed.session.pasteToVmClipboard()
    disposed.scope.stop()
    resolveDisposedRead('disposed text')
    expect(await disposedPaste).toBe(false)

    expect(api.writeDesktopClipboard).not.toHaveBeenCalled()
    expect(notificationMocks.success).not.toHaveBeenCalled()
    expect(notificationMocks.error).not.toHaveBeenCalled()
  })

  it('writes only to the captured workspace and suppresses completion feedback after switching mid-write', async () => {
    const id = `viewer-${String(++count)}`
    useDesktopStore().setConnected(id, `/ws/desktop/${id}/`)
    const { session, workspaceId } = surface(id)
    let resolveWrite!: () => void
    vi.mocked(api.writeDesktopClipboard).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveWrite = () => {
          resolve({ text: '' })
        }
      }),
    )

    const pending = session.pasteToVmClipboard('native text')
    expect(api.writeDesktopClipboard).toHaveBeenCalledExactlyOnceWith(id, 'native text')
    workspaceId.value = `${id}-new`
    resolveWrite()
    expect(await pending).toBe(false)
    expect(notificationMocks.success).not.toHaveBeenCalled()
    expect(notificationMocks.error).not.toHaveBeenCalled()
  })

  it('rejects read-only or concurrent operations without starting another browser read', async () => {
    const id = `viewer-${String(++count)}`
    const store = useDesktopStore()
    store.setConnected(id, `/ws/desktop/${id}/`)
    const { session } = surface(id)
    const readText = vi.fn(() => Promise.resolve('local text'))
    stubNavigatorClipboard({ readText })
    store.setComputerUseActive(true)
    expect(await session.pasteToVmClipboard()).toBe(false)
    expect(readText).not.toHaveBeenCalled()

    store.setComputerUseActive(false)
    let resolveRead!: (value: string) => void
    stubNavigatorClipboard({ readText: () => new Promise((resolve) => (resolveRead = resolve)) })
    const pending = session.pasteToVmClipboard()
    expect(session.clipboardBusy.value).toBe(true)
    expect(await session.pasteToVmClipboard('second paste')).toBe(false)
    expect(api.writeDesktopClipboard).not.toHaveBeenCalled()
    resolveRead('first paste')
    expect(await pending).toBe(true)
    expect(api.writeDesktopClipboard).toHaveBeenCalledExactlyOnceWith(id, 'first paste')
    expect(session.clipboardBusy.value).toBe(false)
  })
})
