/**
 * Workspace REST API service.
 */

import type {
  ImageCaptureInput,
  ImageCaptureResult,
  Workspace,
  WorkspaceCreateInput,
  WorkspaceCreateResult,
  WorkspaceProcess,
  WorkspaceRecreateResult,
  WorkspaceTask,
  WorkspaceUpdateInput,
  WorkspaceUpdateResult,
} from '@opencuria/client/types/workspaces'
import {
  createDesktopApi,
  type DesktopControl,
  type DesktopRenewal,
} from '@opencuria/client/desktop'
import { createImagesApi } from '@opencuria/client/settings'
import type { DesktopStatus, DesktopViewerIntent } from '@opencuria/chat-core/desktopViewer'
import {
  get,
  post,
  del,
  patch,
  getApiClient,
  postDuringClipboardGesture,
  type RequestRealm,
} from './api'

/**
 * IDs can come from the address bar (`/workspaces/:id`); path parameters are
 * percent-encoded, so a crafted link cannot point authenticated requests at
 * other API paths.
 */
function at(id: string) {
  return { workspace_id: id }
}

function atProcess(workspaceId: string, processId: string) {
  return { workspace_id: workspaceId, process_id: processId }
}

export function listWorkspaces(runnerId?: string): Promise<Workspace[]> {
  return get('/workspaces/', { query: runnerId ? { runner_id: runnerId } : {} })
}

export function getWorkspace(id: string): Promise<Workspace> {
  return get('/workspaces/{workspace_id}/', { path: at(id) })
}

export function createWorkspace(data: WorkspaceCreateInput): Promise<WorkspaceCreateResult> {
  const { image_id: imageId, ...rest } = data
  return post('/workspaces/', { body: { ...rest, image_instance_id: imageId } })
}

export function updateWorkspace(
  id: string,
  data: WorkspaceUpdateInput,
): Promise<WorkspaceUpdateResult> {
  return patch('/workspaces/{workspace_id}/', { path: at(id), body: data })
}

export function deleteWorkspace(id: string): Promise<WorkspaceTask> {
  return del('/workspaces/{workspace_id}/', { path: at(id) })
}

export function stopWorkspace(id: string): Promise<WorkspaceTask> {
  return post('/workspaces/{workspace_id}/stop/', { path: at(id) })
}

export function resumeWorkspace(id: string): Promise<WorkspaceTask> {
  return post('/workspaces/{workspace_id}/resume/', { path: at(id) })
}

/** Reset (own version) or update (latest version); workspace data is lost. */
export function recreateWorkspace(id: string, imageId: string): Promise<WorkspaceRecreateResult> {
  return post('/workspaces/{workspace_id}/recreate/', {
    path: at(id),
    body: { image_id: imageId },
  })
}

// --- Terminal API ---

/** `clientId` is the realtime connection that owns the shell; it closes with it. */
export function startTerminal(
  id: string,
  cols = 80,
  rows = 24,
  clientId: string | null = null,
): Promise<{ task_id: string }> {
  return post('/workspaces/{workspace_id}/terminal/', {
    path: at(id),
    body: { cols, rows, ...(clientId === null ? {} : { client_id: clientId }) },
  })
}

// --- Desktop API (shared with mobile: `@opencuria/client/desktop`) ---

const desktopApi = createDesktopApi(getApiClient)

export function startDesktop(
  id: string,
  intent: DesktopViewerIntent,
  signal?: AbortSignal,
): Promise<{ task_id: string }> {
  return desktopApi.start(id, intent, signal)
}

/** Single-use ticket for the viewer URL; access tokens never enter URLs. */
export function issueDesktopTicket(id: string): Promise<{ ticket: string; expires_in: number }> {
  return desktopApi.ticket(id)
}

export function stopDesktop(id: string, intent: DesktopViewerIntent): Promise<{ task_id: string }> {
  return desktopApi.stop(id, intent)
}

export function renewDesktop(
  id: string,
  intent: DesktopViewerIntent,
  signal?: AbortSignal,
): Promise<DesktopRenewal> {
  return desktopApi.renew(id, intent, signal)
}

export function getDesktopStatus(
  id: string,
  viewerClientId?: string,
  signal?: AbortSignal,
): Promise<DesktopStatus> {
  return desktopApi.status(id, viewerClientId, signal)
}

export function takeDesktopControl(id: string, viewerClientId: string): Promise<DesktopControl> {
  return desktopApi.takeControl(id, viewerClientId)
}

export function releaseDesktopControl(id: string, viewerClientId: string): Promise<DesktopControl> {
  return desktopApi.releaseControl(id, viewerClientId)
}

export function writeDesktopClipboard(id: string, text: string): Promise<{ text: string }> {
  return desktopApi.writeClipboard(id, text)
}

export function readDesktopClipboard(id: string): Promise<{ text: string }> {
  return desktopApi.readClipboard(id)
}

/** Atomically copy the VM selection without leaving the browser's copy gesture. */
export function copyDesktopSelectionDuringGesture(
  id: string,
  realm: RequestRealm,
  shift = false,
): string {
  const response = postDuringClipboardGesture(
    `/workspaces/${encodeURIComponent(id)}/desktop/clipboard/read/`,
    { copy_selection: true, shift },
    realm,
  )
  const text =
    typeof response === 'object' && response !== null && 'text' in response
      ? response.text
      : undefined
  if (typeof text !== 'string') throw new Error('Invalid clipboard response')
  return text
}

// --- Background process API (workspace-bound) ---

export function listProcesses(workspaceId: string): Promise<WorkspaceProcess[]> {
  return get('/workspaces/{workspace_id}/processes/', { path: at(workspaceId) })
}

/** Fetch processes reconciled against the runner's current live state. */
export function listLiveProcesses(workspaceId: string): Promise<WorkspaceProcess[]> {
  return get('/workspaces/{workspace_id}/processes/', {
    path: at(workspaceId),
    query: { live: true },
  })
}

export function stopProcess(workspaceId: string, processId: string): Promise<WorkspaceProcess> {
  return post('/workspaces/{workspace_id}/processes/{process_id}/stop/', {
    path: atProcess(workspaceId, processId),
  })
}

export function restartProcess(workspaceId: string, processId: string): Promise<WorkspaceProcess> {
  return post('/workspaces/{workspace_id}/processes/{process_id}/restart/', {
    path: atProcess(workspaceId, processId),
  })
}

export async function deleteProcess(workspaceId: string, processId: string): Promise<void> {
  await del('/workspaces/{workspace_id}/processes/{process_id}/', {
    path: atProcess(workspaceId, processId),
  })
}

// --- Workspace image instance API ---

export function createWorkspaceImageInstance(
  workspaceId: string,
  data: ImageCaptureInput,
): Promise<ImageCaptureResult> {
  return post('/workspaces/{workspace_id}/image-instances/', { path: at(workspaceId), body: data })
}

// --- Captured images, image definitions and runner builds ---

export const {
  listCaptured: listCapturedImages,
  renameCaptured: renameCapturedImage,
  createWorkspace: createWorkspaceFromCapturedImage,
  listDefinitions: listImageDefinitions,
  createDefinition: createImageDefinition,
  duplicateDefinition: duplicateImageDefinition,
  updateDefinition: updateImageDefinition,
  activateDefinition: activateImageDefinition,
  listRunnerBuilds: listRunnerImageBuilds,
  createRunnerBuild: createRunnerImageBuild,
  updateRunnerBuild: updateRunnerImageBuild,
  runnerBuildLog: getRunnerImageBuildLog,
} = createImagesApi(getApiClient)
