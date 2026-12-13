import { afterEach, describe, expect, it, vi } from 'vitest'

import { bindDesktopClipboard, createDesktopClipboardReader } from './desktopClipboard'
import { present } from '@/components/queries.fixtures'

function createFrame() {
  const frame = document.createElement('iframe')
  document.body.appendChild(frame)
  const doc = present(frame.contentDocument)
  doc.body.innerHTML = '<canvas tabindex="0"></canvas>'
  const canvas = present(doc.querySelector('canvas'))
  canvas.focus()
  return {
    frame,
    doc,
    win: present(frame.contentWindow),
    canvas,
  }
}

function keyboard(
  win: Window,
  target: EventTarget,
  type: 'keydown' | 'keyup',
  options: KeyboardEventInit,
): KeyboardEvent {
  const event = new win.KeyboardEvent(type, { bubbles: true, cancelable: true, ...options })
  target.dispatchEvent(event)
  return event
}

function pasteEvent(
  win: Window,
  target: EventTarget,
  text: string,
  types: string[] = ['text/plain'],
) {
  const event = new win.Event('paste', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'clipboardData', {
    value: { getData: vi.fn(() => text), types },
  })
  target.dispatchEvent(event)
  return event
}

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('bindDesktopClipboard', () => {
  it.each([
    ['Control', { ctrlKey: true }],
    ['Meta', { metaKey: true }],
  ] as const)('forwards %s+C as a balanced guest Control chord', (_name, modifier) => {
    const { frame, doc, win, canvas } = createFrame()
    const copy = vi.fn()
    const paste = vi.fn(() => Promise.resolve(true))
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy,
      paste,
    })
    const forwarded: { type: string; key: string; code: string; ctrl: boolean }[] = []
    canvas.addEventListener('keydown', (event) => {
      const key = event
      forwarded.push({ type: 'keydown', key: key.key, code: key.code, ctrl: key.ctrlKey })
    })
    canvas.addEventListener('keyup', (event) => {
      const key = event
      forwarded.push({ type: 'keyup', key: key.key, code: key.code, ctrl: key.ctrlKey })
    })

    const original = keyboard(win, canvas, 'keydown', { key: 'c', ...modifier })

    expect(original.defaultPrevented).toBe(true)
    expect(copy).toHaveBeenCalledOnce()
    expect(copy).toHaveBeenCalledWith(win)
    expect(forwarded).toEqual([
      ...['Meta', 'Control', 'Shift'].flatMap((key) => [
        { type: 'keyup', key, code: `${key}Left`, ctrl: false },
        { type: 'keyup', key, code: `${key}Right`, ctrl: false },
      ]),
      { type: 'keydown', key: 'Control', code: 'ControlLeft', ctrl: true },
      { type: 'keydown', key: 'c', code: 'KeyC', ctrl: true },
      { type: 'keyup', key: 'c', code: 'KeyC', ctrl: true },
      { type: 'keyup', key: 'Control', code: 'ControlLeft', ctrl: false },
    ])
    cleanup()
    expect(doc.querySelector('[aria-label="Desktop clipboard input"]')).toBeNull()
  })

  it('uses synchronous HTTP selection copy once, releases Mac modifiers and does not replay guest C', () => {
    const { frame, doc, win, canvas } = createFrame()
    Object.defineProperty(win.navigator, 'clipboard', { configurable: true, value: undefined })
    const copy = vi.fn()
    const copySelectionDuringGesture = vi.fn()
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy,
      copySelectionDuringGesture,
      paste: () => Promise.resolve(true),
    })
    const forwarded: [string, string, string, boolean][] = []
    canvas.addEventListener('keydown', (event) => {
      const key = event
      forwarded.push(['keydown', key.key, key.code, key.ctrlKey])
    })
    canvas.addEventListener('keyup', (event) => {
      const key = event
      forwarded.push(['keyup', key.key, key.code, key.ctrlKey])
    })

    const original = keyboard(win, canvas, 'keydown', {
      key: 'c',
      metaKey: true,
      shiftKey: true,
    })

    expect(original.defaultPrevented).toBe(true)
    expect(copySelectionDuringGesture).toHaveBeenCalledOnce()
    expect(copySelectionDuringGesture).toHaveBeenCalledWith(win, true)
    expect(copy).not.toHaveBeenCalled()
    expect(forwarded).toEqual(
      ['Meta', 'Control', 'Shift'].flatMap((key) => [
        ['keyup', key, `${key}Left`, false],
        ['keyup', key, `${key}Right`, false],
      ]),
    )
    cleanup()
    expect(doc.querySelector('[aria-label="Desktop clipboard input"]')).toBeNull()
  })

  it('replays a copy on the focused SVG element of the frame, else on its body', () => {
    const { frame, doc, win, canvas } = createFrame()
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy: vi.fn(),
      paste: vi.fn(() => Promise.resolve(true)),
    })
    const svg = doc.createElementNS('http://www.w3.org/2000/svg', 'svg')
    svg.setAttribute('tabindex', '0')
    doc.body.appendChild(svg)
    svg.focus()
    expect(doc.activeElement).toBe(svg)
    const replayed = (target: EventTarget) => {
      const keys: string[] = []
      target.addEventListener('keydown', (event) => {
        if (event.target === target && event instanceof win.KeyboardEvent) keys.push(event.key)
      })
      return keys
    }
    const onSvg = replayed(svg)
    keyboard(win, svg, 'keydown', { key: 'c', ctrlKey: true })
    expect(onSvg).toEqual(['Control', 'c'])
    svg.blur()
    canvas.blur()
    const onBody = replayed(doc.body)
    keyboard(win, doc.body, 'keydown', { key: 'c', ctrlKey: true })
    expect(onBody).toEqual(['Control', 'c'])
    cleanup()
  })

  it('blocks Ctrl/Cmd clipboard traffic while disabled, including native paste', () => {
    const { frame, doc, win, canvas } = createFrame()
    const copy = vi.fn()
    const paste = vi.fn(() => Promise.resolve(true))
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => false,
      blocked: () => true,
      copy,
      paste,
    })
    const input = present(
      doc.querySelector<HTMLTextAreaElement>('[aria-label="Desktop clipboard input"]'),
    )
    const receivedByCanvas: string[] = []
    const receivedByInput: string[] = []
    for (const type of ['keydown', 'keyup', 'paste'] as const) {
      canvas.addEventListener(type, () => receivedByCanvas.push(type))
      input.addEventListener(type, () => receivedByInput.push(type))
    }

    for (const target of [canvas, input]) {
      target.focus()
      for (const [key, modifier] of [
        ['c', { ctrlKey: true }],
        ['v', { metaKey: true }],
      ] as const) {
        const down = keyboard(win, target, 'keydown', { key, ...modifier })
        const up = keyboard(win, target, 'keyup', { key, ...modifier })
        expect(down.defaultPrevented).toBe(true)
        expect(up.defaultPrevented).toBe(true)
      }
      const nativePaste = pasteEvent(win, target, 'blocked text')
      expect(nativePaste.defaultPrevented).toBe(true)
      expect(doc.activeElement).toBe(target)
    }

    expect(doc.activeElement).toBe(input)
    expect(receivedByCanvas).toEqual([])
    expect(receivedByInput).toEqual([])
    expect(copy).not.toHaveBeenCalled()
    expect(paste).not.toHaveBeenCalled()
    cleanup()
  })

  it('forwards Shift+Ctrl+V to the terminal only after VM paste succeeds', async () => {
    const { frame, doc, win, canvas } = createFrame()
    const paste = vi.fn(() => Promise.resolve(true))
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy: vi.fn(),
      paste,
    })
    const forwarded: [string, string, boolean, boolean][] = []
    for (const type of ['keydown', 'keyup'] as const) {
      canvas.addEventListener(type, (event) => {
        const key = event
        forwarded.push([type, key.key, key.ctrlKey, key.shiftKey])
      })
    }

    keyboard(win, canvas, 'keydown', { key: 'v', ctrlKey: true, shiftKey: true })
    const input = present(
      doc.querySelector<HTMLTextAreaElement>('[aria-label="Desktop clipboard input"]'),
    )
    pasteEvent(win, input, 'terminal text')
    await Promise.resolve()
    await Promise.resolve()

    expect(paste).toHaveBeenCalledWith('terminal text')
    expect(forwarded).toContainEqual(['keydown', 'Shift', true, true])
    expect(forwarded).toContainEqual(['keydown', 'v', true, true])
    expect(forwarded).toContainEqual(['keyup', 'v', true, true])
    expect(forwarded).toContainEqual(['keyup', 'Shift', true, false])
    expect(forwarded[forwarded.length - 1]).toEqual(['keyup', 'Control', false, false])
    cleanup()
  })

  it('excludes local editors but permits Kasm remote keyboard input', () => {
    const { frame, doc, win, canvas } = createFrame()
    const copy = vi.fn()
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy,
      paste: () => Promise.resolve(true),
    })
    const editors: HTMLElement[] = [
      doc.createElement('input'),
      doc.createElement('textarea'),
      doc.createElement('div'),
    ]
    present(editors[2]).setAttribute('contenteditable', 'true')
    doc.body.append(...editors)
    for (const editor of editors) {
      keyboard(win, editor, 'keydown', { key: 'c', ctrlKey: true })
    }
    expect(copy).not.toHaveBeenCalled()

    const kasmInput = doc.createElement('textarea')
    kasmInput.id = 'noVNC_keyboardinput'
    doc.body.appendChild(kasmInput)
    keyboard(win, kasmInput, 'keydown', { key: 'c', ctrlKey: true })
    expect(copy).toHaveBeenCalledOnce()
    expect(copy).toHaveBeenCalledWith(win)
    cleanup()
    expect(canvas.isConnected).toBe(true)
  })

  it('never forwards a failed or disposed native paste and restores focus on cleanup', async () => {
    const { frame, doc, win, canvas } = createFrame()
    const failedPaste = vi.fn(() => Promise.resolve(false))
    const cleanup = bindDesktopClipboard(frame, {
      enabled: () => true,
      copy: vi.fn(),
      paste: failedPaste,
    })
    const forwarded: string[] = []
    canvas.addEventListener('keydown', (event) => forwarded.push(event.key))
    keyboard(win, canvas, 'keydown', { key: 'v', ctrlKey: true })
    const input = present(
      doc.querySelector<HTMLTextAreaElement>('[aria-label="Desktop clipboard input"]'),
    )
    pasteEvent(win, input, 'rejected')
    await Promise.resolve()
    await Promise.resolve()
    expect(failedPaste).toHaveBeenCalledOnce()
    expect(forwarded).toEqual([])

    keyboard(win, canvas, 'keydown', { key: 'v', ctrlKey: true })
    cleanup()
    expect(doc.activeElement).toBe(canvas)
    expect(input.isConnected).toBe(false)
    pasteEvent(win, input, 'after disposal')
    await Promise.resolve()
    expect(failedPaste).toHaveBeenCalledOnce()
    expect(forwarded).toEqual([])
  })
})

describe('createDesktopClipboardReader', () => {
  afterEach(() => vi.useRealTimers())

  it('resolves from the clipboard event before querying the fallback', async () => {
    vi.useFakeTimers()
    const fallback = vi.fn(() => Promise.resolve('REST fallback'))
    const reader = createDesktopClipboardReader(fallback)
    const result = reader.read()

    reader.receive('guest clipboard event')

    await expect(result).resolves.toBe('guest clipboard event')
    await vi.advanceTimersByTimeAsync(400)
    expect(fallback).not.toHaveBeenCalled()
  })
})
