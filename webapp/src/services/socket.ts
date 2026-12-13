/** Browser state and frontend commands over the shared realtime transport. */
import { FileTransferError } from '@opencuria/client/files'
import { RealtimeClient } from '@opencuria/client/realtime'
import { RealtimeFileRequests } from '@opencuria/client/realtimeFiles'
import type { FileListResult, FileFindResult } from '@opencuria/client/types/workspaces'
import type { ServerEvents } from '@opencuria/chat-core/generated/realtimeFrontend'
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
// Terminal helpers
// ---------------------------------------------------------------------------

/**
 * Send terminal stdin input to the backend (base64-encoded).
 */
export function sendTerminalInput(workspaceId: string, terminalId: string, data: string): void {
  if (workspaceTransitioning(workspaceId)) return
  client?.emit('frontend:terminal_input', {
    workspace_id: workspaceId,
    terminal_id: terminalId,
    data,
  })
}

/**
 * Notify the backend of a terminal resize.
 */
export function sendTerminalResize(
  workspaceId: string,
  terminalId: string,
  cols: number,
  rows: number,
): void {
  if (workspaceTransitioning(workspaceId)) return
  client?.emit('frontend:terminal_resize', {
    workspace_id: workspaceId,
    terminal_id: terminalId,
    cols,
    rows,
  })
}

/**
 * Request terminal close.
 */
export function sendTerminalClose(workspaceId: string, terminalId: string): void {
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
