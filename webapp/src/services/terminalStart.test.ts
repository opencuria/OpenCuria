import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { requestTerminal } from './terminalStart'
import type * as Socket from './socket'
import { makeSocket, sentCommands, type MockSocket } from './socket.fixtures'

const { io, startTerminal } = vi.hoisted(() => ({
  io: vi.fn(),
  startTerminal: vi.fn<(...args: unknown[]) => Promise<{ task_id: string }>>(),
}))
vi.mock('socket.io-client', () => ({ io }))
vi.mock('./workspaces.api', () => ({ startTerminal }))

const GRID = { cols: 100, rows: 30 }
let socket: MockSocket
let service: typeof Socket

function started(terminalId: string, taskId: string, position: number): void {
  socket.trigger('terminal:started', {
    workspace_id: 'ws-1',
    terminal_id: terminalId,
    task_id: taskId,
    position,
  })
}

beforeEach(async () => {
  vi.useFakeTimers()
  socket = makeSocket()
  io.mockReturnValue(socket)
  service = await import('./socket')
  service.connect()
  socket.connect()
})

afterEach(() => {
  service.disconnect()
  vi.useRealTimers()
})

describe('requestTerminal', () => {
  it("starts the shell for this page's connection", async () => {
    startTerminal.mockResolvedValue({ task_id: 'task-1' })
    const request = requestTerminal('ws-1', GRID)
    expect(startTerminal).toHaveBeenCalledWith('ws-1', 100, 30, service.getConnectionId())
    await vi.advanceTimersByTimeAsync(0)
    started('mine', 'task-1', 0)
    await expect(request.started).resolves.toEqual({ terminalId: 'mine', position: 0 })
  })

  it('closes a shell that starts after nobody waits for it', async () => {
    startTerminal.mockResolvedValue({ task_id: 'task-1' })
    const request = requestTerminal('ws-1', GRID)
    request.abandon()
    await vi.advanceTimersByTimeAsync(0)
    started('late', 'task-1', 0)
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([
      { workspace_id: 'ws-1', terminal_id: 'late' },
    ])
  })
})
