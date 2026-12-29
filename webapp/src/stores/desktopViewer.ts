/**
 * Vue binding of the shared desktop viewer coordinator
 * (`@opencuria/chat-core/desktopViewer`). Sessions are wrapped in `reactive`
 * so components and stores watch them directly; lease rules live in the
 * shared package and are identical on mobile.
 */
import { reactive } from 'vue'
import {
  createDesktopViewerCoordinator,
  createViewerClientId,
  type ViewerSession,
} from '@opencuria/chat-core/desktopViewer'
import * as api from '@/services/workspaces.api'

// Deliberately not persisted: another browser tab must never inherit this intent.
export const desktopViewerClientId = createViewerClientId()

const coordinator = createDesktopViewerCoordinator({
  viewerClientId: desktopViewerClientId,
  track: (session) => reactive(session),
  // Resolve the REST functions per call so module mocks and spies apply.
  transport: {
    start: (workspaceId, intent, signal) => api.startDesktop(workspaceId, intent, signal),
    stop: (workspaceId, intent) => api.stopDesktop(workspaceId, intent),
    renew: (workspaceId, intent, signal) => api.renewDesktop(workspaceId, intent, signal),
    status: (workspaceId, viewerClientId, signal) =>
      api.getDesktopStatus(workspaceId, viewerClientId, signal),
  },
})

type Coordinator = typeof coordinator

export const desktopViewerSession = (workspaceId: string): ViewerSession =>
  coordinator.session(workspaceId)
export const refreshDesktopViewer = (...args: Parameters<Coordinator['refresh']>) =>
  coordinator.refresh(...args)
export const retainDesktopViewer = (...args: Parameters<Coordinator['retain']>): void => {
  coordinator.retain(...args)
}
export const acquireDesktopViewer = (...args: Parameters<Coordinator['acquire']>) =>
  coordinator.acquire(...args)
export const closeDesktopViewer = (workspaceId: string) => coordinator.close(workspaceId)
export const releaseDesktopViewer = (...args: Parameters<Coordinator['release']>) =>
  coordinator.release(...args)
export const reconnectDesktopViewer = (...args: Parameters<Coordinator['reconnect']>) =>
  coordinator.reconnect(...args)
export const resumeDesktopViewer = (workspaceId: string) => coordinator.resume(workspaceId)
