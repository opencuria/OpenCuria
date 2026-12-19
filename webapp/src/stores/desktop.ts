/**
 * Desktop session store — manages the KasmVNC desktop session state.
 *
 * `isOpen` controls the desktop modal. The session itself (proxy URL,
 * connection state) is independent of the modal: closing the modal keeps
 * the session running so the side-panel live view stays alive.
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { desktopViewerClientId } from '@/stores/desktopViewer'

/** The viewer lease this tab asked for and the state the runner reports for it. */
function createViewerIntent() {
  const intentRevision = ref<number | null>(null)
  const viewerLeaseState = ref('unknown')
  const viewerOwned = computed(
    () => intentRevision.value !== null && viewerLeaseState.value === 'held',
  )

  function setViewerIntent(revision: number | null, state: string): void {
    intentRevision.value = revision
    viewerLeaseState.value = state
  }

  return { intentRevision, viewerLeaseState, viewerOwned, setViewerIntent }
}

/** Computer-use runs that drive the desktop; `active` stands for a run of unknown ID. */
function createComputerUseRuns() {
  const runs = ref<Set<string>>(new Set())
  const computerUseActive = computed(() => runs.value.size > 0)

  function setComputerUseActive(active: boolean): void {
    runs.value = active ? new Set(['active']) : new Set()
  }

  function markComputerUseStarted(runId: string): void {
    const next = new Set(runs.value)
    next.add(runId)
    runs.value = next
  }

  function markComputerUseFinished(runId: string): void {
    const next = new Set(runs.value)
    next.delete(runId)
    next.delete('active')
    runs.value = next
  }

  return {
    computerUseActive,
    setComputerUseActive,
    markComputerUseStarted,
    markComputerUseFinished,
  }
}

/**
 * Who controls the desktop input: a user who took control (agents' desktop
 * and browser actions wait meanwhile), this tab's viewer in particular, and
 * agents asking the user to take over.
 */
function createInputControl() {
  const userControl = ref(false)
  const ownControl = ref(false)
  const requests = ref<Set<string>>(new Set())
  const controlRequested = computed(() => requests.value.size > 0)

  function setControl(user: boolean, own: boolean): void {
    userControl.value = user
    ownControl.value = own
  }

  /** Track one agent's request to take over (`waiting` false settles it). */
  function setControlRequest(id: string, waiting: boolean): void {
    if (requests.value.has(id) === waiting) return
    const next = new Set(requests.value)
    if (waiting) next.add(id)
    else next.delete(id)
    requests.value = next
  }

  return { userControl, ownControl, controlRequested, setControl, setControlRequest }
}

/** The proxied KasmVNC session of one workspace. */
function createDesktopConnection() {
  const isConnecting = ref(false)
  const isConnected = ref(false)
  const proxyUrl = ref<string | null>(null)
  const workspaceId = ref<string | null>(null)

  function setConnecting(wsId: string): void {
    workspaceId.value = wsId
    isConnecting.value = true
  }

  function setConnected(wsId: string, url: string): void {
    workspaceId.value = wsId
    proxyUrl.value = url
    isConnected.value = true
    isConnecting.value = false
  }

  function setDisconnected(): void {
    proxyUrl.value = null
    isConnected.value = false
    isConnecting.value = false
  }

  return {
    isConnecting,
    isConnected,
    proxyUrl,
    workspaceId,
    setConnecting,
    setConnected,
    setDisconnected,
  }
}

export const useDesktopStore = defineStore('desktop', () => {
  const viewer = createViewerIntent()
  const computerUse = createComputerUseRuns()
  const control = createInputControl()
  const connection = createDesktopConnection()
  /** An agent drives the desktop and this tab has not taken control. */
  const agentDriving = computed(
    () => computerUse.computerUseActive.value && !control.ownControl.value,
  )
  const isOpen = ref(false)
  const viewerGeneration = ref(0)

  function open(): void {
    isOpen.value = true
  }

  function close(): void {
    isOpen.value = false
  }

  /** Remount the KasmVNC iframe without stopping the runner session. */
  function bumpViewer(): void {
    viewerGeneration.value += 1
  }

  function reset(): void {
    viewer.setViewerIntent(null, 'unknown')
    isOpen.value = false
    connection.setDisconnected()
    computerUse.setComputerUseActive(false)
    control.setControl(false, false)
    connection.workspaceId.value = null
    viewerGeneration.value = 0
  }

  return {
    viewerClientId: desktopViewerClientId,
    ...viewer,
    isOpen,
    ...connection,
    ...computerUse,
    ...control,
    agentDriving,
    viewerGeneration,
    open,
    close,
    bumpViewer,
    reset,
  }
})
