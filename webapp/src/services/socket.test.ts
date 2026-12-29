import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STORED, writeStored } from '@/lib/browserStorage'
import { present } from '@/components/queries.fixtures'
import { makeSocket, sentCommands, type MockSocket } from './socket.fixtures'

const { io } = vi.hoisted(() => ({ io: vi.fn() }))
vi.mock('socket.io-client', () => ({ io }))

let socket: MockSocket
let service: typeof import('./socket')

beforeEach(async () => {
  vi.resetModules()
  vi.clearAllMocks()
  const { createPinia, setActivePinia } = await import('pinia')
  setActivePinia(createPinia())
  socket = makeSocket()
  io.mockReturnValue(socket)
  service = await import('./socket')
})

afterEach(() => {
  service.disconnect()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('browser realtime adapter', () => {
  it('reflects connection state and resumes on tab visibility without retaining disposed listeners', () => {
    const listener = vi.fn()
    service.onEvent('workspace:error', listener)
    service.connect()
    socket.connect()
    expect(service.isConnected.value).toBe(true)
    socket.trigger('workspace:error', {})
    expect(listener).toHaveBeenCalledOnce()
    socket.disconnect()
    expect(service.isConnected.value).toBe(false)
    document.dispatchEvent(new Event('visibilitychange'))
    expect(service.isConnected.value).toBe(true)
    expect(socket.connect).toHaveBeenCalledTimes(2)
    service.disconnect()
    document.dispatchEvent(new Event('visibilitychange'))
    socket.trigger('workspace:error', {})
    expect(service.isConnected.value).toBe(false)
    expect(socket.connect).toHaveBeenCalledTimes(2)
    expect(listener).toHaveBeenCalledOnce()
  })

  it('uses the REST client for auth recovery and reads the latest browser token on reconnect', async () => {
    const { getApiClient } = await import('./api')
    const refresh = vi.spyOn(getApiClient(), 'refreshAccessToken').mockResolvedValue(false)
    service.connect()
    socket.trigger('connect_error', new Error('Unauthorized'))
    await vi.waitFor(() => {
      expect(refresh).toHaveBeenCalledOnce()
    })
    expect(socket.connect).not.toHaveBeenCalled()
    refresh.mockResolvedValue(true)
    socket.trigger('connect_error', new Error('Unauthorized'))
    await vi.waitFor(() => {
      expect(service.isConnected.value).toBe(true)
    })
    writeStored(STORED.accessToken, 'refreshed-token')
    const authenticate = present(io.mock.calls[0])[1].auth
    const accept = vi.fn()
    authenticate(accept)
    expect(accept).toHaveBeenCalledWith({ token: 'refreshed-token' })
  })

  it('follows a shell and fences terminal and file commands of a transitioning workspace', async () => {
    let transitioning = false
    service.fenceWorkspaceTransitions((workspaceId) => workspaceId === 'ws-1' && transitioning)
    service.connect()
    socket.connect()
    const shown: string[] = []
    const open = () =>
      service.openTerminal({
        workspaceId: 'ws-1',
        terminalId: 'terminal-1',
        started: { position: 0 },
        decode: (data) => new TextEncoder().encode(atob(data)),
        onOutput: (bytes) => shown.push(new TextDecoder().decode(bytes)),
        onSkipped: vi.fn(),
        onLive: vi.fn(),
        onClosed: vi.fn(),
        onRefused: vi.fn(),
      })
    const address = { workspace_id: 'ws-1', terminal_id: 'terminal-1' }
    const link = open()
    socket.trigger('terminal:output', { ...address, data: btoa('$ '), position: 0 })
    expect(shown).toEqual(['$ '])
    link.write('aGk=')
    expect(sentCommands(socket, 'frontend:terminal_input')).toEqual([{ ...address, data: 'aGk=' }])

    transitioning = true
    socket.emit.mockClear()
    link.write('aGk=')
    service.closeTerminal('ws-1', 'terminal-2')
    await expect(service.findWorkspaceFiles('ws-1', 'a', 50)).rejects.toMatchObject({
      code: 'workspace_transitioning',
    })
    await expect(service.listWorkspaceFiles('ws-1', '/workspace')).rejects.toMatchObject({
      code: 'workspace_transitioning',
    })
    expect(socket.emit).not.toHaveBeenCalled()

    transitioning = false
    service.closeTerminal('ws-1', 'terminal-2')
    link.close()
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([
      { ...address, terminal_id: 'terminal-2' },
      address,
    ])

    // The view goes after the connection of its user did.
    const last = open()
    service.disconnect()
    last.close()
    expect(sentCommands(socket, 'frontend:terminal_close')).toEqual([])
  })

  it('loads directory trees and file suggestions without view listeners and cancels on reset', async () => {
    const { useFileExplorerStore } = await import('@/stores/fileExplorer')
    service.connect()
    socket.connect()
    const store = useFileExplorerStore()
    const listing = store.fetchDirectory('ws-1', '/workspace')
    const request = present(
      socket.emit.mock.calls.find(([event]) => event === 'frontend:files_list'),
    )[1]
    const entries = [{ name: 'a.txt', path: '/workspace/a.txt', type: 'file', size: 3 }]
    socket.trigger('files:list_result', { ...request, entries })
    await listing
    expect(store.tree).toMatchObject(entries)

    const search = store.findFiles('ws-1', 'a', 10)
    const find = present(
      socket.emit.mock.calls.find(([event]) => event === 'frontend:files_find'),
    )[1]
    expect(find.limit).toBe(10)
    socket.trigger('files:find_result', {
      ...find,
      paths: [{ name: 'a.txt', path: '/workspace/a.txt' }],
      truncated: false,
    })
    await expect(search).resolves.toEqual(['/workspace/a.txt'])

    const pending = store.fetchDirectory('ws-1', '/workspace')
    const late = present(
      socket.emit.mock.calls.filter(([event]) => event === 'frontend:files_list').slice(-1)[0],
    )[1]
    const pendingSearch = store.findFiles('ws-1', 'a')
    store.reset()
    await pending
    await expect(pendingSearch).resolves.toEqual([])
    socket.trigger('files:list_result', { ...late, entries })
    expect(store.tree).toEqual([])
    expect(store.loadingPaths.size).toBe(0)
    expect(socket.emit).toHaveBeenLastCalledWith('frontend:unsubscribe_workspace', {
      workspace_id: 'ws-1',
    })
  })
})
