import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { FakeResizeObserver } from '@/components/observers.fixtures'
import { present } from '@/components/queries.fixtures'
import { STORED_FAMILIES, storedFamilyKey, writeStored } from '@/lib/browserStorage'
import * as service from '@/services/socket'
import {
  dropConnection,
  makeSocket,
  sentCommands,
  type MockSocket,
} from '@/services/socket.fixtures'
import WorkspaceTerminal from './WorkspaceTerminal.vue'

const { io, startTerminal, emulators, panel } = vi.hoisted(() => ({
  /** The room for the emulator; none while its tab is hidden. */
  panel: { width: 0, resized: (): void => undefined },
  io: vi.fn(),
  startTerminal: vi.fn<() => Promise<{ task_id: string }>>(),
  emulators: new Array<{
    screen: string
    type: (text: string) => void
    focus: () => void
    resize: (cols: number) => void
    disposed: boolean
  }>(),
}))
vi.mock('socket.io-client', () => ({ io }))
vi.mock('@/services/workspaces.api', () => ({ startTerminal }))
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class {
    // Like the real one, which reads the `100%` of a hidden element as 100 pixels.
    fit = () => emulators[0]?.resize((panel.width || 100) / 10)
  },
}))
vi.mock('@xterm/xterm', () => ({
  Terminal: class {
    cols = 80
    rows = 24
    screen = ''
    disposed = false
    type: (text: string) => void = () => undefined
    loadAddon = vi.fn()
    open = vi.fn()
    focus = vi.fn()
    sized: (grid: { cols: number; rows: number }) => void = () => undefined

    constructor() {
      emulators.push(this)
    }
    onResize(listener: (grid: { cols: number; rows: number }) => void): void {
      this.sized = listener
    }
    resize(cols: number): void {
      if (cols === this.cols) return
      this.cols = cols
      this.sized({ cols, rows: this.rows })
    }
    onData(listener: (text: string) => void): void {
      this.type = listener
    }
    write(data: string | Uint8Array): void {
      this.screen += typeof data === 'string' ? data : new TextDecoder().decode(data)
    }
    writeln(line: string): void {
      this.write(`${line}\r\n`)
    }
    dispose(): void {
      this.disposed = true
    }
  },
}))

class PanelObserver extends FakeResizeObserver {
  constructor(callback: ResizeObserverCallback) {
    super()
    panel.resized = () => {
      callback([], this)
    }
  }
}

const ADDRESS = { workspace_id: 'ws-1', terminal_id: 't1' }
let socket: MockSocket
let wrapper: VueWrapper

async function mountTerminal(): Promise<void> {
  wrapper = mount(WorkspaceTerminal, { props: { workspaceId: 'ws-1' }, attachTo: document.body })
  await flushPromises()
}

function emulator() {
  return present(emulators[0])
}

async function showPanel(width: number): Promise<void> {
  panel.width = width
  panel.resized()
  await flushPromises()
}

async function startShell(terminalId = 't1'): Promise<void> {
  socket.trigger('terminal:started', {
    workspace_id: 'ws-1',
    terminal_id: terminalId,
    task_id: 'task-1',
    position: 0,
  })
  await flushPromises()
}

beforeEach(() => {
  emulators.length = 0
  startTerminal.mockReset().mockResolvedValue({ task_id: 'task-1' })
  panel.width = 800
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => panel.width)
  vi.stubGlobal('ResizeObserver', PanelObserver)
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    callback(0)
    return 0
  })
  socket = makeSocket()
  io.mockReturnValue(socket)
  service.connect()
  socket.connect()
})

afterEach(() => {
  wrapper.unmount()
  service.disconnect()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('WorkspaceTerminal', () => {
  it('connects the emulator with the shell and closes it with the view', async () => {
    await mountTerminal()
    expect(wrapper.text()).toBe('Starting terminal…')
    await startShell()
    expect(wrapper.text()).toBe('')

    socket.trigger('terminal:output', { ...ADDRESS, data: btoa('$ '), position: 0 })
    emulator().type('ls')
    expect(emulator().screen).toBe('$ ')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([
      { ...ADDRESS, data: btoa('ls') },
    ])
    socket.trigger('terminal:error', { ...ADDRESS, error: 'Workspace is busy' })
    expect(emulator().screen).toContain('\x1b[31m[Workspace is busy]')

    wrapper.unmount()
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([ADDRESS])
    expect(emulator().disposed).toBe(true)
  })

  it('keeps the size of its program while its tab is hidden', async () => {
    await mountTerminal()
    await startShell()
    await showPanel(0)
    await showPanel(800)
    await showPanel(600)
    const sizes = sentCommands(socket, 'frontend:terminal_resize')
    expect(sizes).toEqual([
      { ...ADDRESS, cols: 80, rows: 24 },
      { ...ADDRESS, cols: 60, rows: 24 },
    ])
  })

  it('takes the focus once the shell is there, but not from a message being written', async () => {
    const composer = document.body.appendChild(document.createElement('textarea'))
    composer.focus()
    await mountTerminal()
    await startShell()
    expect(emulator().focus).not.toHaveBeenCalled()

    composer.remove()
    socket.trigger('terminal:closed', { ...ADDRESS, reason: 'exited' })
    await flushPromises()
    await wrapper.get('[data-testid="terminal-new"]').trigger('click')
    await flushPromises()
    await startShell('t2')
    expect(emulator().focus).toHaveBeenCalledTimes(1)
  })

  it('keeps the screen during an interruption and says that it is one', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    await mountTerminal()
    await startShell()
    dropConnection(socket)
    await vi.advanceTimersByTimeAsync(1_000)
    expect(wrapper.text()).toBe('Reconnecting…')
    socket.connect()
    socket.trigger('terminal:attached', { ...ADDRESS, position: 0 })
    await flushPromises()
    expect(wrapper.text()).toBe('')
  })

  it('comes back to its shell after a reload', async () => {
    writeStored(storedFamilyKey(STORED_FAMILIES.terminal, 'ws-1'), 't1')
    await mountTerminal()
    expect(wrapper.text()).toBe('Reconnecting…')
    socket.trigger('terminal:attached', { ...ADDRESS, position: 0 })
    await flushPromises()
    expect(wrapper.text()).toBe('')
  })

  it('offers a new shell once this one ended', async () => {
    await mountTerminal()
    await startShell()
    socket.trigger('terminal:closed', { ...ADDRESS, reason: 'idle' })
    await flushPromises()
    expect(wrapper.text()).toContain('Terminal closed after inactivity')
    // Out of the full-screen program that ended with it.
    expect(emulator().screen).toContain('\x1b[?1049l')
    expect(emulator().screen).not.toContain('inactivity')

    await wrapper.get('[data-testid="terminal-new"]').trigger('click')
    expect(wrapper.text()).toBe('Starting terminal…')
    expect(emulator().screen).toContain('\x1b[33m[Terminal closed after inactivity]')
    await flushPromises()
    await startShell('t2')
    expect(wrapper.text()).toBe('')
  })

  it('shows why the start failed and tries again when asked', async () => {
    startTerminal.mockRejectedValueOnce(new Error('SSH down'))
    await mountTerminal()
    expect(wrapper.text()).toContain('SSH down')
    await wrapper.get('[data-testid="terminal-new"]').trigger('click')
    await flushPromises()
    await startShell()
    expect(wrapper.text()).toBe('')
  })
})
