import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

import { useNotificationStore } from '@/stores/notifications'
import { copyToClipboard, useClipboardStore } from './clipboard'
import { writeClipboardText } from '@/lib/clipboardWrite'
import { present } from '@/components/queries.fixtures'

vi.mock('vue-sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
}))

const originalClipboard = navigator.clipboard
// jsdom may lack ClipboardItem although the DOM types declare it.
const originalClipboardItem: unknown = Reflect.get(globalThis, 'ClipboardItem')
const ownExecCommand = Object.getOwnPropertyDescriptor(document, 'execCommand')

function restoreExecCommand(): void {
  if (ownExecCommand) Object.defineProperty(document, 'execCommand', ownExecCommand)
  else Reflect.deleteProperty(document, 'execCommand')
}

type ClipboardItemValues = Record<string, unknown>

class TestClipboardItem {
  constructor(readonly values: ClipboardItemValues) {}
}

function stubClipboard(value: unknown): void {
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value,
  })
}

function stubClipboardItem(): void {
  vi.stubGlobal('ClipboardItem', TestClipboardItem)
}

function stubExecCommand(
  result: boolean,
  dispatchCopy = true,
): {
  exec: ReturnType<typeof vi.fn>
  setData: ReturnType<typeof vi.fn>
} {
  const setData = vi.fn()
  const exec = vi.fn((command: string) => {
    if (command === 'copy' && dispatchCopy) {
      const event = new Event('copy', { bubbles: true, cancelable: true })
      Object.defineProperty(event, 'clipboardData', {
        value: { setData },
      })
      document.dispatchEvent(event)
    }
    return result
  })
  Object.defineProperty(document, 'execCommand', {
    configurable: true,
    writable: true,
    value: exec,
  })
  return { exec, setData }
}

function deferred<T>(): {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (reason?: unknown) => void
} {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

describe('clipboard operations', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
    vi.clearAllMocks()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    restoreExecCommand()
    stubClipboard(originalClipboard)
    if (originalClipboardItem !== undefined) vi.stubGlobal('ClipboardItem', originalClipboardItem)
    document.body.innerHTML = ''
  })

  it('uses the modern text writer and returns its actual success', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard({ writeText })
    const { exec } = stubExecCommand(false)

    await expect(writeClipboardText('abc123')).resolves.toBe(true)
    expect(writeText).toHaveBeenCalledWith('abc123')
    expect(exec).not.toHaveBeenCalled()
  })

  it('uses an HTTP execCommand copy event with plain text and preserves focus and selection', async () => {
    stubClipboard(undefined)
    const { exec, setData } = stubExecCommand(true)
    const target = document.createElement('p')
    target.textContent = 'selected text'
    document.body.appendChild(target)
    const focusTarget = document.createElement('button')
    document.body.appendChild(focusTarget)
    focusTarget.focus()
    const selection = present(document.getSelection())
    const range = document.createRange()
    range.selectNodeContents(target)
    selection.removeAllRanges()
    selection.addRange(range)
    const selectedRange = selection.getRangeAt(0).cloneRange()

    await expect(writeClipboardText('copy payload')).resolves.toBe(true)

    expect(exec).toHaveBeenCalledWith('copy')
    expect(setData).toHaveBeenCalledOnce()
    expect(setData).toHaveBeenCalledWith('text/plain', 'copy payload')
    expect(document.activeElement).toBe(focusTarget)
    expect(selection.rangeCount).toBe(1)
    expect(selection.getRangeAt(0).toString()).toBe('selected text')
    expect(selection.getRangeAt(0).commonAncestorContainer).toBe(
      selectedRange.commonAncestorContainer,
    )
    expect(document.querySelector('textarea')).toBeNull()
    expect(document.querySelector('span')).toBeNull()
  })

  it('requires both execCommand success and an explicit copy-event payload', async () => {
    stubClipboard(undefined)
    const commandFailed = stubExecCommand(false)
    await expect(writeClipboardText('text')).resolves.toBe(false)
    expect(commandFailed.setData).toHaveBeenCalledWith('text/plain', 'text')

    const noCopyEvent = stubExecCommand(true, false)
    await expect(writeClipboardText('text')).resolves.toBe(false)
    expect(noCopyEvent.setData).not.toHaveBeenCalled()
  })

  it('uses the no-dialog async execCommand fallback with the exact produced text', async () => {
    stubClipboard(undefined)
    vi.stubGlobal('ClipboardItem', undefined)
    const { exec, setData } = stubExecCommand(true)
    const secret = 'exact async clipboard payload\nsecond line'
    const loader = vi.fn(() => Promise.resolve(secret))
    const notifications = useNotificationStore()
    const info = vi.spyOn(notifications, 'info')
    const error = vi.spyOn(notifications, 'error')

    await expect(
      copyToClipboard(loader, 'VM clipboard', { fallback: 'none', success: 'silent' }),
    ).resolves.toBe(true)

    expect(loader).toHaveBeenCalledOnce()
    expect(exec).toHaveBeenCalledWith('copy')
    expect(setData).toHaveBeenCalledOnce()
    expect(setData).toHaveBeenCalledWith('text/plain', secret)
    expect(info).not.toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()
    expect(JSON.stringify(info.mock.calls.concat(error.mock.calls))).not.toContain(secret)
  })

  it('does not run the async execCommand fallback after its producer is aborted', async () => {
    stubClipboard(undefined)
    vi.stubGlobal('ClipboardItem', undefined)
    const { exec } = stubExecCommand(true)
    const text = deferred<string>()
    const controller = new AbortController()
    const notifications = useNotificationStore()
    const error = vi.spyOn(notifications, 'error')
    const operation = copyToClipboard(() => text.promise, 'VM clipboard', {
      fallback: 'none',
      signal: controller.signal,
    })

    controller.abort()
    text.resolve('late private text')
    await expect(operation).resolves.toBe(false)

    expect(exec).not.toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()
    expect(useClipboardStore().request).toBeNull()
  })

  it('shows a generic error when the producer throws, without retaining or exposing payload', async () => {
    const secret = 'never expose this content'
    const notifications = useNotificationStore()
    const error = vi.spyOn(notifications, 'error')
    const loader = vi.fn(() => {
      throw new Error(secret)
    })

    await expect(copyToClipboard(loader, 'artifact')).resolves.toBe(false)

    expect(useClipboardStore().request).toBeNull()
    expect(error).toHaveBeenCalledOnce()
    expect(JSON.stringify(error.mock.calls)).not.toContain(secret)
  })

  it('aborts pending fallback work without stale content or toast after late completion', async () => {
    stubClipboard({})
    const text = deferred<string>()
    const controller = new AbortController()
    const store = useClipboardStore()
    const notifications = useNotificationStore()
    const info = vi.spyOn(notifications, 'info')
    const error = vi.spyOn(notifications, 'error')
    const operation = copyToClipboard(() => text.promise, 'artifact', {
      signal: controller.signal,
    })

    expect(store.request?.loading).toBe(true)
    controller.abort()
    await expect(operation).resolves.toBe(false)
    expect(store.request).toBeNull()

    text.resolve('late private content')
    await Promise.resolve()
    expect(store.request).toBeNull()
    expect(info).not.toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()

    const lateFailure = deferred<string>()
    const failedController = new AbortController()
    const failedOperation = copyToClipboard(() => lateFailure.promise, 'artifact', {
      signal: failedController.signal,
    })
    failedController.abort()
    await expect(failedOperation).resolves.toBe(false)
    lateFailure.reject(new Error('private late failure'))
    await Promise.resolve()

    expect(store.request).toBeNull()
    expect(info).not.toHaveBeenCalled()
    expect(error).not.toHaveBeenCalled()
  })
})

describe('clipboard cancellation boundaries', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    stubClipboard(originalClipboard)
    restoreExecCommand()
  })

  it('rejects a deferred Blob after cancellation before payload delivery', async () => {
    stubClipboardItem()
    const text = deferred<string>()
    const controller = new AbortController()
    let blob!: Promise<Blob>
    const write = vi.fn(async (items: TestClipboardItem[]) => {
      blob = present(items[0]).values['text/plain'] as Promise<Blob>
      await blob
    })
    stubClipboard({ write })
    const notifications = useNotificationStore()
    const info = vi.spyOn(notifications, 'info')
    const operation = copyToClipboard(() => text.promise, 'VM clipboard', {
      signal: controller.signal,
    })
    expect(write).toHaveBeenCalledOnce()
    controller.abort()
    text.resolve('stale VM text')
    await expect(blob).rejects.toThrow('Copy cancelled')
    await expect(operation).resolves.toBe(false)
    expect(useClipboardStore().request).toBeNull()
    expect(info).not.toHaveBeenCalled()
  })

  it('does not report success for a native write completed after cancellation', async () => {
    const pending = deferred<undefined>()
    const controller = new AbortController()
    stubClipboard({ writeText: vi.fn(() => pending.promise) })
    const info = vi.spyOn(useNotificationStore(), 'info')
    const operation = copyToClipboard('old text', 'message', { signal: controller.signal })
    controller.abort()
    pending.resolve(undefined)
    await expect(operation).resolves.toBe(false)
    expect(info).not.toHaveBeenCalled()
  })
})
