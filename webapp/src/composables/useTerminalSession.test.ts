import { flushPromises, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiRequestError } from '@opencuria/client/api'
import { ConnectionError } from '@opencuria/client/connection'
import { readStored, STORED_FAMILIES, storedFamilyKey, writeStored } from '@/lib/browserStorage'
import {
  dropConnection,
  makeSocket,
  sentCommands,
  type MockSocket,
} from '@/services/socket.fixtures'
import * as service from '@/services/socket'
import { mountComposable } from './composableHost.fixtures'
import { useTerminalSession } from './useTerminalSession'

const { io, startTerminal } = vi.hoisted(() => ({
  io: vi.fn(),
  startTerminal: vi.fn<(...args: unknown[]) => Promise<{ task_id: string }>>(),
}))
vi.mock('socket.io-client', () => ({ io }))
vi.mock('@/services/workspaces.api', () => ({ startTerminal }))

const OWN_SHELL = storedFamilyKey(STORED_FAMILIES.terminal, 'ws-1')
let socket: MockSocket
let views: VueWrapper[] = []

/** A mounted session and all its screen shows; notes stand in brackets. */
function mountSession() {
  const screen = { text: '', focused: 0 }
  const { result: session, wrapper } = mountComposable(() =>
    useTerminalSession('ws-1', {
      measure: () => Promise.resolve({ cols: 100, rows: 30 }),
      show: (bytes) => {
        screen.text += new TextDecoder().decode(bytes)
      },
      release: () => {
        screen.text += '<plain>'
      },
      note: (text, kind) => {
        screen.text += `[${kind}: ${text}]`
      },
      focus: () => {
        screen.focused += 1
      },
    }),
  )
  views.push(wrapper)
  void session.open()
  return { session, screen, wrapper }
}

function shell(event: string, terminalId: string, data = {}): void {
  socket.trigger(`terminal:${event}`, { workspace_id: 'ws-1', terminal_id: terminalId, ...data })
}

function output(terminalId: string, text: string, position: number): void {
  shell('output', terminalId, { data: btoa(text), position })
}

/** Every start gets its own task and succeeds with shell `t<n>` once the test says so. */
async function startShell(id: number): Promise<void> {
  await flushPromises()
  shell('started', `t${String(id)}`, { task_id: `task-${String(id)}`, position: 0 })
  await flushPromises()
}

async function reconnect(): Promise<void> {
  dropConnection(socket)
  await flushPromises()
  socket.connect()
  await flushPromises()
}

function address(terminalId: string) {
  return { workspace_id: 'ws-1', terminal_id: terminalId }
}

beforeEach(() => {
  let task = 0
  startTerminal
    .mockReset()
    .mockImplementation(() => Promise.resolve({ task_id: `task-${String(++task)}` }))
  socket = makeSocket()
  Object.assign(socket, { id: 'connection-1' })
  io.mockReturnValue(socket)
  service.connect()
  socket.connect()
})

afterEach(() => {
  views.forEach((view) => {
    view.unmount()
  })
  views = []
  service.disconnect()
  vi.useRealTimers()
})

describe('a new shell', () => {
  it('starts for this connection in the size of the screen', async () => {
    const { session, screen } = mountSession()
    expect(session.phase.value).toBe('starting')
    await startShell(1)
    expect(startTerminal.mock.calls).toEqual([['ws-1', 100, 30, 'connection-1']])
    expect(session.phase.value).toBe('running')
    expect(screen.focused).toBe(1)

    output('t1', '$ ', 0)
    output('other', 'x', 0)
    session.type('ls\r')
    session.type('ü')
    session.resize({ cols: 90, rows: 20 })
    expect(screen.text).toBe('$ ')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([
      { ...address('t1'), data: btoa('ls\r') },
      { ...address('t1'), data: 'w7w=' },
    ])
    expect(sentCommands(socket, 'frontend:terminal_resize')).toEqual([
      { ...address('t1'), cols: 100, rows: 30 },
      { ...address('t1'), cols: 90, rows: 20 },
    ])
  })

  it('waits for the connection first', async () => {
    dropConnection(socket)
    const { session } = mountSession()
    await flushPromises()
    expect(startTerminal).not.toHaveBeenCalled()
    socket.connect()
    await startShell(1)
    expect(session.phase.value).toBe('running')
    expect(startTerminal).toHaveBeenCalledOnce()
  })

  it('says why it failed and starts again when asked', async () => {
    startTerminal.mockRejectedValueOnce(new ApiRequestError(409, 'Workspace is stopped', 'busy'))
    const { session } = mountSession()
    await flushPromises()
    expect(session.phase.value).toBe('failed')
    expect(session.message.value).toBe('Workspace is stopped')

    // Its reason does not change with the connection.
    await reconnect()
    expect(session.phase.value).toBe('failed')
    void session.start()
    await startShell(1)
    expect(session.phase.value).toBe('running')
  })

  it.each([
    ['a gateway', () => new ApiRequestError(502, 'Bad Gateway')],
    ['the network', () => new ConnectionError()],
  ])('starts again by itself when %s had no server behind it', async (_name, error) => {
    startTerminal.mockRejectedValueOnce(error())
    const { session } = mountSession()
    await flushPromises()
    expect(session.phase.value).toBe('failed')
    expect(session.message.value).toBe(
      'The server did not answer. Check your connection and try again.',
    )

    await reconnect()
    await startShell(1)
    expect(session.phase.value).toBe('running')
  })

  it('is started anew when the connection it was started for breaks', async () => {
    const { session } = mountSession()
    await flushPromises()
    await reconnect()
    expect(startTerminal).toHaveBeenCalledTimes(2)
    // The first one is up after all, but belongs to nobody.
    shell('started', 't1', { task_id: 'task-1', position: 0 })
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([address('t1')])
    await startShell(2)
    expect(session.phase.value).toBe('running')
    session.type('a')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([
      { ...address('t2'), data: btoa('a') },
    ])
  })
})

describe('an interruption', () => {
  it('leaves the shell and its screen and catches up', async () => {
    vi.useFakeTimers()
    const { session, screen } = mountSession()
    await vi.advanceTimersByTimeAsync(0)
    shell('started', 't1', { task_id: 'task-1', position: 0 })
    await vi.advanceTimersByTimeAsync(0)
    output('t1', 'one ', 0)

    dropConnection(socket)
    await vi.advanceTimersByTimeAsync(999)
    expect(session.interrupted.value).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(session.interrupted.value).toBe(true)
    expect(session.phase.value).toBe('running')
    session.type('x')

    socket.connect()
    expect(sentCommands(socket, 'frontend:terminal_attach')).toEqual([
      { ...address('t1'), position: 4 },
    ])
    shell('attached', 't1', { position: 4 })
    output('t1', 'e two', 3)
    expect(session.interrupted.value).toBe(false)
    expect(screen.text).toBe('one  two')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([
      { ...address('t1'), data: btoa('x') },
    ])
    expect(startTerminal).toHaveBeenCalledOnce()
  })

  it('is not mentioned when it was short', async () => {
    vi.useFakeTimers()
    const { session } = mountSession()
    await vi.advanceTimersByTimeAsync(0)
    shell('started', 't1', { task_id: 'task-1', position: 0 })
    await vi.advanceTimersByTimeAsync(0)
    dropConnection(socket)
    socket.connect()
    shell('attached', 't1', { position: 0 })
    await vi.advanceTimersByTimeAsync(5_000)
    expect(session.interrupted.value).toBe(false)
  })

  it('says where output is missing', async () => {
    const { screen } = mountSession()
    await startShell(1)
    output('t1', 'one', 0)
    await reconnect()
    shell('attached', 't1', { position: 90 })
    output('t1', 'end', 90)
    expect(screen.text).toBe('one[notice: Some output is missing here]end')
  })

  it('says that what was typed was refused for now', async () => {
    const { session, screen } = mountSession()
    await startShell(1)
    session.type('ls')
    shell('error', 't2', { error: 'Not this one' })
    shell('error', 't1', { error: 'Workspace is busy' })
    expect(screen.text).toBe('[error: Workspace is busy]')
    expect(session.phase.value).toBe('running')
  })
})

describe('a reloaded page', () => {
  it('goes on with the shell of this tab', async () => {
    writeStored(OWN_SHELL, 't9')
    const { session, screen } = mountSession()
    await flushPromises()
    expect(session.phase.value).toBe('restoring')
    expect(sentCommands(socket, 'frontend:terminal_attach')).toEqual([
      { ...address('t9'), position: null },
    ])
    shell('attached', 't9', { position: 40 })
    output('t9', 'vim', 40)
    expect(session.phase.value).toBe('running')
    expect(screen.text).toBe('vim')
    // The user is somewhere else on the page.
    expect(screen.focused).toBe(0)

    // The emulator answers a question that vim asked long ago.
    session.type('\u001b[?1;2c')
    session.type(':q')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([
      { ...address('t9'), data: btoa(':q') },
    ])
    expect(startTerminal).not.toHaveBeenCalled()
  })

  it('starts a new shell without a word when the old one is gone', async () => {
    writeStored(OWN_SHELL, 't9')
    const { session, screen } = mountSession()
    await flushPromises()
    shell('closed', 't9', { reason: 'unknown' })
    expect(readStored(OWN_SHELL)).toBeNull()
    await startShell(1)
    expect(session.phase.value).toBe('running')
    expect(screen.text).toBe('')
    expect(readStored(OWN_SHELL)).toBe('t1')
  })
})

describe('the end of a shell', () => {
  it.each([
    ['idle', 'Terminal closed after inactivity'],
    ['detached', 'Terminal closed after a long interruption'],
    ['evicted', 'Terminal closed: too many open terminals'],
    ['unknown', 'The terminal is no longer running'],
    ['exited', 'Terminal session ended'],
    [undefined, 'Terminal session ended'],
  ])('is told with its reason (%s)', async (reason, message) => {
    const { session, screen, wrapper } = mountSession()
    await startShell(1)
    expect(readStored(OWN_SHELL)).toBe('t1')
    shell('closed', 't2', { reason: 'idle' })
    expect(session.phase.value).toBe('running')

    shell('closed', 't1', reason === undefined ? {} : { reason })
    expect(session.phase.value).toBe('ended')
    expect(session.message.value).toBe(message)
    expect(screen.text).toBe('<plain>')
    expect(readStored(OWN_SHELL)).toBeNull()

    // It stays ended until the user wants a new one.
    await reconnect()
    expect(session.phase.value).toBe('ended')
    void session.start()
    // Between the output of the two.
    expect(screen.text).toBe(`<plain>[notice: ${message}]`)
    await startShell(2)
    expect(session.phase.value).toBe('running')
    wrapper.unmount()
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([address('t2')])
  })

  it('comes with the view, also while the shell still starts', async () => {
    const { wrapper } = mountSession()
    await flushPromises()
    wrapper.unmount()
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([])
    shell('started', 't1', { task_id: 'task-1', position: 0 })
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([address('t1')])
    expect(sentCommands(socket, 'frontend:unsubscribe_workspace')).toEqual([
      { workspace_id: 'ws-1' },
    ])
  })
})
