/** A Socket.IO client socket on which a test plays the server. */
import { vi } from 'vitest'

export interface MockSocket {
  connected: boolean
  on: ReturnType<typeof vi.fn>
  off: ReturnType<typeof vi.fn>
  emit: ReturnType<typeof vi.fn>
  connect: ReturnType<typeof vi.fn>
  disconnect: ReturnType<typeof vi.fn>
  /** Deliver a server event. */
  trigger: (event: string, data?: unknown) => void
}

export function makeSocket(): MockSocket {
  const handlers = new Map<string, Set<(...args: unknown[]) => void>>()
  const mock: MockSocket = {
    connected: false,
    on: vi.fn((event: string, handler: (...args: unknown[]) => void) => {
      const set = handlers.get(event) ?? new Set()
      set.add(handler)
      handlers.set(event, set)
      return mock
    }),
    off: vi.fn((event: string, handler: (...args: unknown[]) => void) => {
      handlers.get(event)?.delete(handler)
      return mock
    }),
    // The server answers an event that asks for it once it is done with it.
    emit: vi.fn((_event: string, _payload: unknown, answered?: () => void) => {
      answered?.()
    }),
    connect: vi.fn(() => {
      mock.connected = true
      mock.trigger('connect')
    }),
    disconnect: vi.fn(() => {
      mock.connected = false
      mock.trigger('disconnect')
    }),
    trigger: (event: string, data?: unknown) => {
      for (const handler of Array.from(handlers.get(event) ?? [])) handler(data)
    },
  }
  return mock
}

/** The connection breaks as when the server restarts; `socket.connect()` brings it back. */
export function dropConnection(socket: MockSocket): void {
  socket.connected = false
  socket.trigger('disconnect', 'transport close')
}

/** What the page sent for `event` since the last look. */
export function sentCommands(socket: MockSocket, event: string): unknown[] {
  const { calls } = socket.emit.mock
  const sent = calls.filter(([name]) => name === event)
  calls.splice(0, calls.length, ...calls.filter(([name]) => name !== event))
  return sent.map(([, payload]) => payload as unknown)
}
