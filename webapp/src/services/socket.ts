/** Browser state and frontend commands over the shared realtime transport. */
import { FileTransferError } from '@opencuria/client/files'
import { RealtimeClient } from '@opencuria/client/realtime'
import { RealtimeFileRequests } from '@opencuria/client/realtimeFiles'
import { TerminalLink, type TerminalLinkOptions } from '@opencuria/client/terminalLink'
import type { FileListResult, FileFindResult } from '@opencuria/client/types/workspaces'
import type { ClientEvents, ServerEvents } from '@opencuria/chat-core/generated/realtimeFrontend'
import { ref } from 'vue'
import { accessToken } from '@/lib/storedSession'
import { getConfig } from './config'
import { getApiClient } from './api'

export const isConnected = ref(false)
let client: RealtimeClient | null = null
let fileRequests: RealtimeFileRequests | null = null

/** Whether a workspace is starting, stopping or being replaced; registered by the workspace store. */
let workspaceTransitioning: (workspaceId: string) => boolean = () => false

/**
 * Fence terminal and file traffic of transitioning workspaces. The workspace
 * store registers its lifecycle state, so this transport depends on no store.
 */
export function fenceWorkspaceTransitions(isTransitioning: (workspaceId: string) => boolean): void {
  workspaceTransitioning = isTransitioning
}

function getClient(): RealtimeClient {
  if (!client) {
    const api = getApiClient()
    client = new RealtimeClient({
      wsBaseUrl: getConfig().wsBaseUrl,
      getAccessToken: accessToken,
      getContextKey: () => {
        const context = api.getContext()
        return `${String(context.generation)}:${context.baseUrl}:${context.organizationId ?? ''}`
      },
      onContextChange: (callback) => api.onContextChange(callback),
      refreshAccessToken: () => api.refreshAccessToken(),
    })
    client.on('connect', () => {
      isConnected.value = true
    })
    client.on('disconnect', () => {
      isConnected.value = false
    })
  }
  return client
}

function getFileRequests(): RealtimeFileRequests {
  fileRequests ??= new RealtimeFileRequests(getClient().requestPort())
  return fileRequests
}

function handleVisibilityChange(): void {
  if (document.visibilityState === 'visible' && client && !client.isConnected) client.connect()
}

/** Connect the shared transport and resume it when the browser tab becomes visible. */
export function connect(): void {
  document.addEventListener('visibilitychange', handleVisibilityChange)
  getClient().connect()
}

/** Release the transport and all subscriptions on logout or organization switch. */
export function disconnect(): void {
  document.removeEventListener('visibilitychange', handleVisibilityChange)
  client?.dispose()
  client = null
  fileRequests = null
  isConnected.value = false
}

/** Hold a workspace room until the returned release callback is called. */
export function subscribeToWorkspace(workspaceId: string): () => void {
  return getClient().subscribeWorkspace(workspaceId)
}

/** Id of the live connection; terminals started with it close when it ends. */
export function getConnectionId(): string | null {
  return client?.connectionId ?? null
}

/** Register a listener for a server event of the realtime contract. */
export function onEvent<E extends keyof ServerEvents>(
  event: E,
  callback: (data: ServerEvents[E]) => void,
): () => void {
  return getClient().on(event, callback)
}

/** Refresh mounted views after an ordinary transport reconnection. */
export function onReconnect(callback: () => void): () => void {
  return getClient().onReconnect(callback)
}

// ---------------------------------------------------------------------------
// Terminals
// ---------------------------------------------------------------------------

/** Commands that a workspace takes only while it is not starting, stopping or being replaced. */
const FENCED_COMMANDS: ReadonlySet<string> = new Set<keyof ClientEvents>([
  'frontend:terminal_input',
  'frontend:terminal_resize',
  'frontend:terminal_close',
])

/** Follow one shell of the user; the link outlives connections and server restarts. */
export function openTerminal(options: Omit<TerminalLinkOptions, 'realtime'>): TerminalLink {
  const own = getClient()
  const realtime: TerminalLinkOptions['realtime'] = {
    on: own.on.bind(own),
    emit: (event, payload) => {
      // A view may close its shell after the sign-out that ended the connection.
      if (own !== client) return false
      if (FENCED_COMMANDS.has(event) && workspaceTransitioning(options.workspaceId)) return false
      return own.emit(event, payload)
    },
    get isConnected() {
      return own.isConnected
    },
  }
  return new TerminalLink({ ...options, realtime })
}

/** End a shell that no view follows. */
export function closeTerminal(workspaceId: string, terminalId: string): void {
  if (workspaceTransitioning(workspaceId)) return
  client?.emit('frontend:terminal_close', {
    workspace_id: workspaceId,
    terminal_id: terminalId,
  })
}

// ---------------------------------------------------------------------------
// File explorer helpers
// ---------------------------------------------------------------------------

/** List a directory through the shared correlated file transport. */
export async function listWorkspaceFiles(
  workspaceId: string,
  path: string,
  signal?: AbortSignal,
): Promise<FileListResult> {
  if (workspaceTransitioning(workspaceId)) {
    throw new FileTransferError('Workspace is transitioning', 'workspace_transitioning')
  }
  return getFileRequests().listFiles(workspaceId, path, signal)
}

/** Search workspace files through the shared correlated file transport. */
export async function findWorkspaceFiles(
  workspaceId: string,
  query: string,
  limit: number,
  signal?: AbortSignal,
): Promise<FileFindResult> {
  if (workspaceTransitioning(workspaceId)) {
    throw new FileTransferError('Workspace is transitioning', 'workspace_transitioning')
  }
  return getFileRequests().findFiles(workspaceId, query, limit, signal)
}
