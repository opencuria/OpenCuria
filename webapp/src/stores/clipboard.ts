/**
 * Plain-text clipboard: copy with common feedback, and the ephemeral manual-copy
 * fallback. Never persisted, logged, toasted with content or sent to the server.
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { asyncClipboard, copyWithExecCommand, writeClipboardText } from '@/lib/clipboardWrite'
import { useNotificationStore } from './notifications'

export const useClipboardStore = defineStore('clipboard', () => {
  const request = ref<{
    label: string
    text: string
    loading: boolean
    loadFailed: boolean
    error: string
  } | null>(null)
  const busy = ref(false)
  let resolveRequest: ((ok: boolean) => void) | null = null
  let requestSignal: AbortSignal | undefined
  let removeAbortListener: (() => void) | null = null

  function complete(ok: boolean): void {
    const resolve = resolveRequest
    resolveRequest = null
    removeAbortListener?.()
    removeAbortListener = null
    requestSignal = undefined
    request.value = null
    busy.value = false
    resolve?.(ok)
  }

  function finish(): void {
    complete(false)
  }

  /** A new request replaces any older one and releases its retained content. */
  function requestCopy(
    text: string | Promise<string>,
    label: string,
    signal?: AbortSignal,
  ): Promise<boolean> {
    finish()
    if (signal?.aborted) return Promise.resolve(false)
    const current = { label, text: '', loading: true, loadFailed: false, error: '' }
    requestSignal = signal
    request.value = current
    const result = new Promise<boolean>((resolve) => {
      resolveRequest = resolve
    })
    if (signal) {
      const onAbort = (): void => {
        finish()
      }
      signal.addEventListener('abort', onAbort, { once: true })
      removeAbortListener = () => {
        signal.removeEventListener('abort', onAbort)
      }
    }
    const resolver = resolveRequest
    void Promise.resolve(text).then(
      (value) => {
        if (resolveRequest !== resolver || !request.value) return
        request.value.text = value
        request.value.loading = false
      },
      () => {
        if (resolveRequest !== resolver || !request.value) return
        request.value.loading = false
        request.value.loadFailed = true
        request.value.error = 'Clipboard content could not be loaded. Close and try again.'
      },
    )
    return result
  }

  /** Must be called directly from the retry button's trusted click. */
  async function copyNow(): Promise<void> {
    const current = request.value
    if (!current || current.loading || current.loadFailed || busy.value) return
    const resolver = resolveRequest
    busy.value = true
    const ok = await writeClipboardText(current.text, requestSignal)
    if (resolveRequest !== resolver) return
    busy.value = false
    if (ok) complete(true)
    else current.error = 'Browser copy is blocked. Select the text and press ⌘C or Ctrl+C.'
  }

  return { request, busy, requestCopy, copyNow, finish }
})

export type ClipboardText = string | (() => Promise<string>)

interface CopyOptions {
  success?: 'toast' | 'silent'
  signal?: AbortSignal
  context?: Window
  fallback?: 'dialog' | 'none'
}

/** One copy attempt: what it copies for, where, and whether a retry dialog may open. */
interface CopyRun {
  label: string
  signal: AbortSignal | undefined
  context: Window & typeof globalThis
  allowDialog: boolean
}

function aborted(run: CopyRun): boolean {
  return run.signal?.aborted === true
}

/** `isSecureContext` as the browser reports it; browsers without the flag leave it absent. */
function secureContextFlag(context: Window): boolean | undefined {
  return context.isSecureContext
}

async function copyString(text: string, run: CopyRun): Promise<boolean> {
  const ok = await writeClipboardText(text, run.signal, run.context)
  if (ok || aborted(run) || !run.allowDialog) return ok
  useNotificationStore().error(
    `Failed to copy ${run.label}`,
    'Use Copy now or select the text to copy manually.',
  )
  return useClipboardStore().requestCopy(text, run.label, run.signal)
}

/** Invoke the producer once, synchronously: the modern write and every retry share it. */
function produceOnce(source: () => Promise<string>, run: CopyRun): Promise<string> {
  const text = source().then((value) => {
    if (aborted(run)) throw new Error('Copy cancelled')
    return value
  })
  // Handle a producer rejection even if ClipboardItem construction throws.
  void text.catch(() => undefined)
  return text
}

/**
 * Start writing a promised text through ClipboardItem, which reserves Safari's
 * user gesture. `null` when the browser cannot start the write, decided
 * synchronously so the retry dialog still opens within the same gesture.
 */
function startClipboardItemWrite(text: Promise<string>, run: CopyRun): Promise<boolean> | null {
  const clipboard = asyncClipboard(run.context)
  const Item = run.context.ClipboardItem
  if (typeof clipboard?.write !== 'function' || typeof Item === 'undefined') return null
  const blob = text.then((value) => {
    if (aborted(run)) throw new Error('Copy cancelled')
    return new run.context.Blob([value], { type: 'text/plain' })
  })
  void blob.catch(() => undefined)
  try {
    // A refused write keeps the fresh-click dialog fallback for generic copy
    // actions; desktop keyboard gestures can try the confirmed execCommand path.
    return clipboard.write([new Item({ 'text/plain': blob })]).then(
      () => true,
      () => false,
    )
  } catch {
    return null
  }
}

async function copyProduced(source: () => Promise<string>, run: CopyRun): Promise<boolean> {
  const text = produceOnce(source, run)
  const write = startClipboardItemWrite(text, run)
  if (write && (await write)) return true
  if (aborted(run)) return false
  if (run.allowDialog) return useClipboardStore().requestCopy(text, run.label, run.signal)
  // execCommand clipboard events may still be authorized by this keyboard
  // gesture on HTTP. Require confirmed payload delivery; never copy a
  // cached value or claim success if the browser blocks the command.
  const value = await text
  return !aborted(run) && copyWithExecCommand(value, run.context.document)
}

/** Tell the user how it went: the blocked-copy hint without a dialog, or the copied toast. */
function reportCopy(ok: boolean, run: CopyRun, success: CopyOptions['success']): void {
  const notifications = useNotificationStore()
  if (!ok && !run.allowDialog) {
    notifications.error(
      `Failed to copy ${run.label}`,
      secureContextFlag(run.context) === false
        ? 'Open OpenCuria over HTTPS to enable automatic desktop copying in Safari.'
        : 'Allow clipboard access for OpenCuria in your browser and try again.',
    )
  }
  if (ok && success !== 'silent') notifications.info(`Copied ${run.label}`)
}

/**
 * Copy with common feedback and a selectable retry dialog when blocked.
 * A deferred producer reserves Safari's user gesture by supplying a promise
 * to ClipboardItem immediately, rather than awaiting the text before write().
 */
export async function copyToClipboard(
  source: ClipboardText,
  label: string,
  options: CopyOptions = {},
): Promise<boolean> {
  const notifications = useNotificationStore()
  if (options.signal?.aborted) return false
  const run: CopyRun = {
    label,
    signal: options.signal,
    context: (options.context ?? window) as Window & typeof globalThis,
    allowDialog: options.fallback !== 'none',
  }
  let ok: boolean
  try {
    ok =
      typeof source === 'string' ? await copyString(source, run) : await copyProduced(source, run)
  } catch {
    if (aborted(run)) return false
    notifications.error(
      `Failed to copy ${label}`,
      'Clipboard content could not be loaded. Try again.',
    )
    return false
  }
  if (aborted(run)) return false
  reportCopy(ok, run, options.success)
  return ok
}
