import { asyncClipboard } from './clipboardWrite'

interface DesktopClipboardActions {
  enabled: () => boolean
  blocked?: () => boolean
  copy: (context: Window) => void
  copySelectionDuringGesture?: (context: Window & typeof globalThis, shift: boolean) => void
  paste: (text: string) => Promise<boolean>
}

/** One synthetic key event a replay sends to the remote canvas. */
interface ReplayKey {
  type: string
  key: string
  code: string
  ctrlKey: boolean
  shiftKey?: boolean
}

const MODIFIERS = ['Meta', 'Control', 'Shift']
const EDITABLE = 'input, textarea, [contenteditable="true"]'
const PASTE_FOCUS_MS = 1500

function shortcut(event: KeyboardEvent): 'c' | 'v' | null {
  if (!(event.metaKey || event.ctrlKey) || event.altKey) return null
  const key = event.key.toLowerCase()
  return key === 'c' || key === 'v' ? key : null
}

function suppress(event: Event, preventDefault = true): void {
  if (preventDefault) event.preventDefault()
  event.stopImmediatePropagation()
}

/** Pasted text, read synchronously while the trusted event lives; null for no text. */
function pastedText(data: DataTransfer | null): string | null {
  const text = data?.getData('text/plain')
  if (text === undefined) return null
  // WebKit can expose native text while reporting an empty types list.
  // Still ignore image/file-only pastes rather than replaying stale VM data.
  return text !== '' || Array.from(data?.types ?? []).includes('text/plain') ? text : null
}

/** The clipboard gestures of one same-origin KasmVNC frame. */
class DesktopClipboardBinding {
  private readonly input: HTMLTextAreaElement
  private replaying = false
  private disposed = false
  private pasteTarget: HTMLElement | SVGElement | null = null
  private pasteShift = false
  private focusTimer: ReturnType<typeof setTimeout> | undefined

  constructor(
    private readonly doc: Document,
    private readonly win: Window & typeof globalThis,
    private readonly actions: DesktopClipboardActions,
  ) {
    this.input = doc.createElement('textarea')
    this.input.setAttribute('aria-label', 'Desktop clipboard input')
    this.input.tabIndex = -1
    this.input.style.cssText =
      'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;pointer-events:none;'
  }

  private remoteTarget(event: Event): boolean {
    const target = event.target instanceof this.win.Element ? event.target : null
    // Kasm's IME textarea is remote keyboard input, not a local editor.
    return (
      target === this.input || target?.id === 'noVNC_keyboardinput' || !target?.closest(EDITABLE)
    )
  }

  private eligible(event: Event): boolean {
    return !this.disposed && this.actions.enabled() && this.remoteTarget(event)
  }

  private block(event: Event): boolean {
    if (this.disposed || !this.actions.blocked?.() || !this.remoteTarget(event)) return false
    suppress(event)
    return true
  }

  private readonly restoreFocus = (): void => {
    clearTimeout(this.focusTimer)
    if (this.doc.activeElement === this.input) this.pasteTarget?.focus({ preventScroll: true })
    this.input.value = ''
    this.pasteTarget = null
  }

  private send(target: Element, key: ReplayKey): void {
    target.dispatchEvent(
      new this.win.KeyboardEvent(key.type, {
        key: key.key,
        code: key.code,
        ctrlKey: key.ctrlKey,
        shiftKey: key.shiftKey ?? false,
        bubbles: true,
        cancelable: true,
      }),
    )
  }

  private replay(target: Element, key: 'c' | 'v', shift: boolean): void {
    const code = `Key${key.toUpperCase()}`
    this.replaying = true
    try {
      // Release host modifiers already forwarded by Kasm (Mac Meta maps to
      // Alt). Balanced Linux Control chords avoid stuck keys and double paste.
      for (const modifier of MODIFIERS) {
        this.send(target, { type: 'keyup', key: modifier, code: `${modifier}Left`, ctrlKey: false })
        this.send(target, {
          type: 'keyup',
          key: modifier,
          code: `${modifier}Right`,
          ctrlKey: false,
        })
      }
      this.send(target, { type: 'keydown', key: 'Control', code: 'ControlLeft', ctrlKey: true })
      if (shift)
        this.send(target, {
          type: 'keydown',
          key: 'Shift',
          code: 'ShiftLeft',
          ctrlKey: true,
          shiftKey: true,
        })
      this.send(target, { type: 'keydown', key, code, ctrlKey: true, shiftKey: shift })
      this.send(target, { type: 'keyup', key, code, ctrlKey: true, shiftKey: shift })
      if (shift)
        this.send(target, { type: 'keyup', key: 'Shift', code: 'ShiftLeft', ctrlKey: true })
      this.send(target, { type: 'keyup', key: 'Control', code: 'ControlLeft', ctrlKey: false })
    } finally {
      this.replaying = false
    }
  }

  /** Releases the host modifiers without the cancelable flag of a replay. */
  private releaseModifiers(target: Element): void {
    this.replaying = true
    try {
      for (const modifier of MODIFIERS) {
        for (const side of ['Left', 'Right']) {
          target.dispatchEvent(
            new this.win.KeyboardEvent('keyup', {
              key: modifier,
              code: `${modifier}${side}`,
              bubbles: true,
            }),
          )
        }
      }
    } finally {
      this.replaying = false
    }
  }

  private copy(event: KeyboardEvent, target: HTMLElement | SVGElement): void {
    suppress(event)
    // Start a promise-backed write in the focused iframe's trusted gesture,
    // then send the guest copy. A parent write loses Safari's focus/activation.
    const clipboard = asyncClipboard(this.win)
    const copySelection = this.actions.copySelectionDuringGesture
    if (typeof clipboard?.write !== 'function' && copySelection) {
      // The runner sends exactly one guest copy and returns acknowledged text
      // synchronously. Replaying C here too would race/duplicate that copy.
      this.releaseModifiers(target)
      copySelection(this.win, event.shiftKey)
      return
    }
    this.actions.copy(this.win)
    this.replay(target, 'c', event.shiftKey)
  }

  private preparePaste(event: KeyboardEvent, target: HTMLElement | SVGElement): void {
    // Native paste needs default processing and an editable target on Safari,
    // including HTTP where navigator.clipboard is completely absent.
    suppress(event, false)
    if (target !== this.input) this.pasteTarget = target
    this.pasteShift = event.shiftKey
    this.input.focus({ preventScroll: true })
    clearTimeout(this.focusTimer)
    this.focusTimer = setTimeout(this.restoreFocus, PASTE_FOCUS_MS)
  }

  /** The focused element of the frame (the body when nothing else is focused). */
  private focusTarget(): HTMLElement | SVGElement {
    const active = this.doc.activeElement
    const focusable =
      active instanceof this.win.HTMLElement || active instanceof this.win.SVGElement
    return focusable ? active : this.doc.body
  }

  private readonly keydown = (event: KeyboardEvent): void => {
    if (this.replaying) return
    const key = shortcut(event)
    if (!key || this.block(event) || !this.eligible(event)) return
    if (event.repeat) {
      suppress(event)
      return
    }
    const target = this.focusTarget()
    if (key === 'c') this.copy(event, target)
    else this.preparePaste(event, target)
  }

  private readonly keyup = (event: KeyboardEvent): void => {
    if (this.replaying || !shortcut(event) || this.block(event)) return
    if (this.eligible(event)) suppress(event)
  }

  private readonly paste = (event: ClipboardEvent): void => {
    if (this.block(event) || !this.eligible(event)) return
    suppress(event)
    const text = pastedText(event.clipboardData)
    const target =
      this.pasteTarget ??
      this.doc.querySelector<HTMLElement>('#noVNC_container canvas, canvas[tabindex]')
    const shift = this.pasteShift
    this.restoreFocus()
    if (text === null || !target) return
    void this.actions.paste(text).then((sent) => {
      if (sent && !this.disposed && this.actions.enabled() && target.isConnected)
        this.replay(target, 'v', shift)
    })
  }

  bind(body: HTMLElement): () => void {
    body.appendChild(this.input)
    this.win.addEventListener('keydown', this.keydown, true)
    this.win.addEventListener('keyup', this.keyup, true)
    this.win.addEventListener('paste', this.paste, true)
    return () => {
      this.disposed = true
      this.win.removeEventListener('keydown', this.keydown, true)
      this.win.removeEventListener('keyup', this.keyup, true)
      this.win.removeEventListener('paste', this.paste, true)
      this.restoreFocus()
      this.input.remove()
    }
  }
}

/** Trusted native clipboard gestures for a same-origin KasmVNC canvas. */
export function bindDesktopClipboard(
  frame: HTMLIFrameElement,
  actions: DesktopClipboardActions,
): () => void {
  const doc = frame.contentDocument
  const win = frame.contentWindow as (Window & typeof globalThis) | null
  // The DOM types claim a body; a frame that has not parsed one yet has none.
  const body: HTMLElement | null = doc?.body ?? null
  if (!doc || !win || !body) return () => undefined
  return new DesktopClipboardBinding(doc, win, actions).bind(body)
}

/** Wait for the actual guest clipboard event; bound identical-copy fallback. */
export function createDesktopClipboardReader(fallback: () => Promise<string>) {
  let pending: { receive: (text: string) => void; cancel: () => void } | null = null
  return {
    receive(text: string): void {
      pending?.receive(text)
    },
    cancel(): void {
      pending?.cancel()
    },
    read(): Promise<string> {
      pending?.cancel()
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          if (pending?.receive !== receive) return
          pending = null
          fallback().then(resolve, reject)
        }, 350)
        const receive = (text: string): void => {
          clearTimeout(timer)
          pending = null
          resolve(text)
        }
        pending = {
          receive,
          cancel: () => {
            clearTimeout(timer)
            pending = null
            reject(new Error('Desktop clipboard request cancelled'))
          },
        }
      })
    },
  }
}
