/**
 * Plain-text clipboard: copy with common feedback, and the ephemeral manual-copy
 * fallback. Never persisted, logged, toasted with content or sent to the server.
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { copyWithExecCommand, writeClipboardText } from '@/lib/clipboardWrite'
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

/**
 * Copy with common feedback and a selectable retry dialog when blocked.
 * A deferred producer reserves Safari's user gesture by supplying a promise
 * to ClipboardItem immediately, rather than awaiting the text before write().
 */
export async function copyToClipboard(
  source: ClipboardText,
  label: string,
  options: {
    success?: 'toast' | 'silent'
    signal?: AbortSignal
    context?: Window
    fallback?: 'dialog' | 'none'
  } = {},
): Promise<boolean> {
  const notifications = useNotificationStore()
  if (options.signal?.aborted) return false
  const context = (options.context ?? window) as Window & typeof globalThis
  const clipboard = context.navigator.clipboard
  const Item = context.ClipboardItem
  const allowDialog = options.fallback !== 'none'
  let ok = false
  try {
    if (typeof source === 'string') {
      ok = await writeClipboardText(source, options.signal, context)
      if (!ok && !options.signal?.aborted && allowDialog) {
        notifications.error(
          `Failed to copy ${label}`,
          'Use Copy now or select the text to copy manually.',
        )
        ok = await useClipboardStore().requestCopy(source, label, options.signal)
      }
    } else {
      // Invoke once, synchronously. Both the modern write and retry share it.
      const text = source().then((value) => {
        if (options.signal?.aborted) throw new Error('Copy cancelled')
        return value
      })
      // Handle a producer rejection even if ClipboardItem construction throws.
      void text.catch(() => undefined)
      if (typeof clipboard?.write === 'function' && typeof Item !== 'undefined') {
        const blob = text.then((value) => {
          if (options.signal?.aborted) throw new Error('Copy cancelled')
          return new context.Blob([value], { type: 'text/plain' })
        })
        void blob.catch(() => undefined)
        try {
          await clipboard.write([new Item({ 'text/plain': blob })])
          ok = true
        } catch {
          // Generic copy actions retain the fresh-click dialog fallback.
          // Desktop keyboard gestures can try the confirmed execCommand path below.
        }
      }
      if (!ok && !options.signal?.aborted && !allowDialog) {
        // execCommand clipboard events may still be authorized by this keyboard
        // gesture on HTTP. Require confirmed payload delivery; never copy a
        // cached value or claim success if the browser blocks the command.
        const value = await text
        if (!options.signal?.aborted) ok = copyWithExecCommand(value, context.document)
      }
      if (!ok && !options.signal?.aborted && allowDialog) {
        ok = await useClipboardStore().requestCopy(text, label, options.signal)
      }
    }
  } catch {
    if (options.signal?.aborted) return false
    notifications.error(
      `Failed to copy ${label}`,
      'Clipboard content could not be loaded. Try again.',
    )
    return false
  }
  if (options.signal?.aborted) return false
  if (!ok && !allowDialog) {
    notifications.error(
      `Failed to copy ${label}`,
      context.isSecureContext === false
        ? 'Open OpenCuria over HTTPS to enable automatic desktop copying in Safari.'
        : 'Allow clipboard access for OpenCuria in your browser and try again.',
    )
  }
  if (ok && options.success !== 'silent') notifications.info(`Copied ${label}`)
  return ok
}
