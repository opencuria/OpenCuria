/** Shared desktop actions. Only locally retained surfaces own viewer intents. */
import { errorMessage } from '@opencuria/client/failures'
import { computed, getCurrentScope, onScopeDispose, ref, watch, type Ref } from 'vue'
import { useDesktopStore } from '@/stores/desktop'
import { useNotificationStore } from '@/stores/notifications'
import * as workspacesApi from '@/services/workspaces.api'
import { asyncClipboard, copyWithExecCommand } from '@/lib/clipboardWrite'
import { copyToClipboard } from '@/stores/clipboard'
import { onEvent, onReconnect } from '@/services/socket'
import { computerUseRunId } from '@opencuria/chat-core/desktopSurface'
import {
  acquireDesktopViewer,
  closeDesktopViewer,
  desktopViewerClientId,
  desktopViewerSession,
  reconnectDesktopViewer,
  refreshDesktopViewer,
  releaseDesktopViewer,
  resumeDesktopViewer,
  retainDesktopViewer,
} from '../stores/desktopViewer'

export interface DesktopSessionOptions {
  observer?: boolean
  sleep?: (ms: number) => Promise<void>
  stopPollTimeoutMs?: number
  stopPollIntervalMs?: number
}

type DesktopStore = ReturnType<typeof useDesktopStore>
type ViewerSession = ReturnType<typeof desktopViewerSession>
type Notifications = ReturnType<typeof useNotificationStore>

/** Lifetime bookkeeping shared by the session's parts. */
interface SessionState {
  disposed: boolean
  /** Bumped on every workspace switch; operations of an older one are dropped. */
  workspaceGeneration: number
  reconnectPending: Promise<void> | null
  readonly vmClipboardControllers: Set<AbortController>
  readonly retained: Set<string>
  readonly cleanupFns: (() => void)[]
}

interface VmCopyOptions {
  delayMs?: number
  context?: Window
  fallback?: 'dialog' | 'none'
  loadText?: () => Promise<string>
}

/** Another workspace's viewer is connected or connecting: it keeps the store. */
function otherWorkspaceHoldsViewer(store: DesktopStore, id: string): boolean {
  return Boolean(
    store.workspaceId && store.workspaceId !== id && (store.isConnected || store.isConnecting),
  )
}

/** Mirror the session's status into the store (connection, Computer Use, stale routes). */
function applyStatus(
  store: DesktopStore,
  id: string,
  state: ViewerSession,
  status: NonNullable<ViewerSession['status']>,
): void {
  store.setComputerUseActive(status.computer_use_active)
  store.setControl(status.user_control, status.own_control)
  if (!status.active || !status.proxy_url) {
    // A stale route/status must not preserve an old connected store flag.
    if (store.workspaceId === id) store.setDisconnected()
    return
  }
  if (!state.connecting) {
    store.setConnected(id, status.proxy_url)
    return
  }
  if (status.revision !== null && status.revision !== state.revision) {
    // The old route does not authorize the replacement intent yet.
    // Withdraw its viewer until the new lease is confirmed.
    store.setDisconnected()
  }
  store.setConnecting(id)
}

/**
 * Give up `owner`'s hold on the viewer. Once that ends this tab's intent, no
 * mounted surface mirrors the session: withdraw the route it showed, or a
 * surface mounted later (a stopped workspace started again) loads a dead route
 * instead of starting a new intent.
 */
async function releaseViewer(store: DesktopStore, id: string, owner: object): Promise<void> {
  const viewer = desktopViewerSession(id)
  const heldRevision = viewer.wanted ? viewer.revision : null
  await releaseDesktopViewer(id, owner)
  const ended = heldRevision !== null && !viewer.wanted && viewer.revision === heldRevision
  if (ended && store.workspaceId === id) store.setDisconnected()
}

function applyViewerState(store: DesktopStore, id: string, state: ViewerSession): void {
  const startupFailed = Boolean(state.startupDeadline && !state.connecting && state.error)
  if (startupFailed && store.workspaceId === id) {
    // A failure wins over an older active snapshot retained in the session.
    store.setDisconnected()
  } else if (state.status) {
    applyStatus(store, id, state, state.status)
  }
  store.setViewerIntent(state.wanted ? state.revision : null, state.leaseState)
  if (state.connecting) store.setConnecting(id)
}

/** A promise that resolves false once `signal` aborts (at once if it already has). */
function falseOnAbort(signal: AbortSignal): { promise: Promise<boolean>; dispose: () => void } {
  const listener = { dispose: (): void => undefined }
  const promise = new Promise<boolean>((resolve) => {
    const onAbort = (): void => {
      resolve(false)
    }
    signal.addEventListener('abort', onAbort, { once: true })
    listener.dispose = () => {
      signal.removeEventListener('abort', onAbort)
    }
    if (signal.aborted) onAbort()
  })
  return {
    promise,
    dispose: () => {
      listener.dispose()
    },
  }
}

function abortVmClipboard(state: SessionState): void {
  for (const controller of state.vmClipboardControllers) controller.abort()
  state.vmClipboardControllers.clear()
}

/** Reconnect the viewer once at a time; a remount bumps the viewer of the same workspace. */
function reconnectOnce(
  state: SessionState,
  workspaceId: Ref<string>,
  startDesktop: () => Promise<void>,
): Promise<void> {
  if (state.reconnectPending) return state.reconnectPending
  const desktopStore = useDesktopStore()
  const id = workspaceId.value
  const pending = (async () => {
    const connected = desktopStore.isConnected && desktopStore.workspaceId === id
    const remount = await reconnectDesktopViewer(id, connected, startDesktop)
    if (remount && !state.disposed && workspaceId.value === id) desktopStore.bumpViewer()
  })().finally(() => {
    state.reconnectPending = null
  })
  state.reconnectPending = pending
  return pending
}

/** Checks that an operation started now still targets the same, usable viewer. */
function viewerGuard(workspaceId: Ref<string>, state: SessionState) {
  const desktopStore = useDesktopStore()
  const id = workspaceId.value
  const generation = state.workspaceGeneration
  const sameWorkspace = () =>
    !state.disposed &&
    state.workspaceGeneration === generation &&
    workspaceId.value === id &&
    desktopStore.workspaceId === id
  const usable = () => sameWorkspace() && desktopStore.isConnected && !desktopStore.agentDriving
  return { id, sameWorkspace, usable }
}

type Guard = ReturnType<typeof viewerGuard>

/** The VM clipboard text, read only while the viewer stays usable for this request. */
async function loadVmText(guard: Guard, signal: AbortSignal, options?: VmCopyOptions) {
  const stillUsable = () => !signal.aborted && guard.usable()
  const delayMs = options?.delayMs ?? 0
  if (delayMs > 0) await new Promise<void>((resolve) => window.setTimeout(resolve, delayMs))
  if (!stillUsable()) throw new Error('VM clipboard request is no longer current')
  let text: string
  try {
    text = options?.loadText
      ? await options.loadText()
      : (await workspacesApi.readDesktopClipboard(guard.id)).text
  } catch {
    // Do not expose API/network details through the generic clipboard error.
    throw new Error('Unable to load VM clipboard')
  }
  if (!stillUsable()) throw new Error('VM clipboard request is no longer current')
  return text || ''
}

/** Copy options of a VM clipboard copy: silent, abortable, with the caller's realm and fallback. */
function vmCopyOptions(signal: AbortSignal, options?: VmCopyOptions) {
  return {
    success: 'silent' as const,
    signal,
    ...(options?.context !== undefined ? { context: options.context } : {}),
    ...(options?.fallback !== undefined ? { fallback: options.fallback } : {}),
  }
}

/** Copy the VM clipboard into the browser's; an abort settles it as not copied. */
async function copyVmText(
  guard: Guard,
  signal: AbortSignal,
  options?: VmCopyOptions,
): Promise<boolean> {
  const copyRequest = copyToClipboard(
    () => loadVmText(guard, signal, options),
    'VM clipboard',
    vmCopyOptions(signal, options),
  )
  const aborted = falseOnAbort(signal)
  try {
    return await Promise.race([copyRequest, aborted.promise])
  } finally {
    aborted.dispose()
  }
}

/** Viewer intents of the retained surfaces, mirrored into the desktop store. */
function createViewerLifecycle(
  workspaceId: Ref<string>,
  options: DesktopSessionOptions | undefined,
  state: SessionState,
) {
  const desktopStore = useDesktopStore()
  const session = computed(() => desktopViewerSession(workspaceId.value))
  const error = ref<string | null>(null)
  const owner = {}

  function retain(id: string): void {
    if (options?.observer || state.disposed || state.retained.has(id)) return
    state.retained.add(id)
    retainDesktopViewer(id, owner)
  }

  async function stopDesktopIfActive(id: string): Promise<void> {
    if (!state.retained.delete(id)) return
    await releaseViewer(desktopStore, id, owner)
  }

  // Refcount surfaces, not starts: a later mount protects an existing intent.
  retain(workspaceId.value)
  if (desktopStore.workspaceId && desktopStore.workspaceId !== workspaceId.value)
    desktopStore.setDisconnected()
  const stopStateWatch = watch(
    session,
    (viewer) => {
      const id = workspaceId.value
      if (state.disposed || otherWorkspaceHoldsViewer(desktopStore, id)) return
      error.value = viewer.error
      applyViewerState(desktopStore, id, viewer)
    },
    { deep: true, immediate: true, flush: 'sync' },
  )
  const stopWorkspaceWatch = watch(
    workspaceId,
    (id, previous) => {
      state.workspaceGeneration += 1
      abortVmClipboard(state)
      void stopDesktopIfActive(previous)
      // Previous workspace connection flags must not suppress the new
      // sidebar's auto-start. This is routing state, not inherited ownership.
      if (desktopStore.workspaceId === previous) desktopStore.setDisconnected()
      retain(id)
    },
    { flush: 'sync' },
  )

  function cleanupSocketListeners(): void {
    if (state.disposed) return
    state.disposed = true
    abortVmClipboard(state)
    stopStateWatch()
    stopWorkspaceWatch()
    state.cleanupFns.splice(0).forEach((fn) => {
      fn()
    })
    for (const id of state.retained) void stopDesktopIfActive(id)
  }

  function startDesktop(): Promise<void> {
    if (options?.observer || state.disposed) return Promise.resolve()
    retain(workspaceId.value)
    return acquireDesktopViewer(workspaceId.value)
  }

  return {
    error,
    stopDesktopIfActive,
    cleanupSocketListeners,
    startDesktop,
    stopDesktop: (): Promise<boolean> =>
      options?.observer ? Promise.resolve(true) : closeDesktopViewer(workspaceId.value),
    handleReconnect: () => reconnectOnce(state, workspaceId, startDesktop),
    resumeDesktop: () => resumeDesktopViewer(workspaceId.value),
  }
}

/** Copy and paste between the browser and the VM clipboard, one operation at a time. */
function createVmClipboard(
  workspaceId: Ref<string>,
  state: SessionState,
  notifications: Notifications,
) {
  const clipboardBusy = ref(false)

  async function copyFromVmClipboard(options?: VmCopyOptions): Promise<boolean> {
    const guard = viewerGuard(workspaceId, state)
    if (!guard.usable() || clipboardBusy.value) return false
    clipboardBusy.value = true
    const controller = new AbortController()
    state.vmClipboardControllers.add(controller)
    const { signal } = controller
    try {
      const copied = await copyVmText(guard, signal, options)
      if (!copied || signal.aborted || !guard.sameWorkspace()) return false
      if (options?.fallback !== 'none') notifications.success('Copied from VM')
      return true
    } finally {
      state.vmClipboardControllers.delete(controller)
      clipboardBusy.value = false
    }
  }

  function copySelectionDuringGesture(context: Window, shift = false): boolean {
    const guard = viewerGuard(workspaceId, state)
    if (!guard.usable() || clipboardBusy.value) return false
    clipboardBusy.value = true
    try {
      const text = workspacesApi.copyDesktopSelectionDuringGesture(guard.id, context, shift)
      if (!guard.usable()) return false
      // No Promise/await between the response and execCommand: this is the
      // trusted shortcut's original call stack even on HTTP Safari.
      if (!copyWithExecCommand(text, context.document)) throw new Error('Copy blocked')
      return true
    } catch {
      if (guard.usable())
        notifications.error('Copy failed', 'Unable to copy the desktop selection. Try again.')
      return false
    } finally {
      clipboardBusy.value = false
    }
  }

  function notifyPasteFailure(readingBrowserClipboard: boolean): void {
    notifications.error(
      'Paste failed',
      readingBrowserClipboard
        ? 'Use Cmd/Ctrl+V inside the desktop to paste.'
        : 'Unable to write to the VM clipboard. Please try again.',
    )
  }

  /** The browser clipboard text, or null when the browser cannot read it here. */
  async function readBrowserClipboard(guard: Guard): Promise<string | null> {
    const clipboard = asyncClipboard(window)
    if (typeof clipboard?.readText !== 'function') {
      if (guard.usable())
        notifications.error('Paste failed', 'Use Cmd/Ctrl+V inside the desktop to paste.')
      return null
    }
    return clipboard.readText()
  }

  async function pasteToVmClipboard(plainText?: string): Promise<boolean> {
    const guard = viewerGuard(workspaceId, state)
    if (!guard.usable() || clipboardBusy.value) return false
    clipboardBusy.value = true
    const phase = { readingBrowserClipboard: plainText === undefined }
    try {
      const text = plainText ?? (await readBrowserClipboard(guard))
      phase.readingBrowserClipboard = false
      if (text === null || !guard.usable()) return false
      await workspacesApi.writeDesktopClipboard(guard.id, text)
      if (!guard.usable()) return false
      // Native paste events carry trusted text and must not produce another toast.
      if (plainText === undefined)
        notifications.success('Pasted to VM', 'Local clipboard sent to VM clipboard.')
      return true
    } catch {
      if (guard.usable()) notifyPasteFailure(phase.readingBrowserClipboard)
      return false
    } finally {
      clipboardBusy.value = false
    }
  }

  return { clipboardBusy, copyFromVmClipboard, copySelectionDuringGesture, pasteToVmClipboard }
}

/** Desktop and Computer Use events of the bound workspace. */
function createSocketListeners(workspaceId: Ref<string>, state: SessionState) {
  const desktopStore = useDesktopStore()

  function onComputerUseEvent(
    event: 'harness.subtask_started' | 'harness.subtask_finished',
    apply: (runId: string) => void,
  ): () => void {
    return onEvent(event, (data) => {
      if (data.workspace_id !== workspaceId.value) return
      const runId = computerUseRunId(data)
      if (runId) apply(runId)
    })
  }

  /** `recover` brings the viewer back once the server or the runner is. */
  function setupSocketListeners(recover: () => void): void {
    if (state.disposed || state.cleanupFns.length) return
    state.cleanupFns.push(
      onReconnect(recover),
      onEvent('runner:online', (data) => {
        if (data.workspace_id === workspaceId.value) recover()
      }),
    )
    // Broadcast summaries never convey this tab's membership.
    for (const event of [
      'desktop:started',
      'desktop:stopped',
      'desktop:viewer_released',
      'desktop:control',
    ] as const) {
      state.cleanupFns.push(
        onEvent(event, (data) => {
          if (data.workspace_id !== workspaceId.value) return
          void refreshDesktopViewer(workspaceId.value)
        }),
      )
    }
    state.cleanupFns.push(
      onComputerUseEvent('harness.subtask_started', (runId) => {
        desktopStore.markComputerUseStarted(runId)
      }),
      onComputerUseEvent('harness.subtask_finished', (runId) => {
        desktopStore.markComputerUseFinished(runId)
      }),
    )
  }

  return { setupSocketListeners }
}

export function useDesktopSession(workspaceId: Ref<string>, options?: DesktopSessionOptions) {
  const desktopStore = useDesktopStore()
  const notifications = useNotificationStore()
  const takeControlBusy = ref(false)
  const state: SessionState = {
    disposed: false,
    workspaceGeneration: 0,
    reconnectPending: null,
    vmClipboardControllers: new Set(),
    retained: new Set(),
    cleanupFns: [],
  }
  const lifecycle = createViewerLifecycle(workspaceId, options, state)
  if (getCurrentScope()) onScopeDispose(lifecycle.cleanupSocketListeners)

  /** Take the desktop input (agents wait) or give it back; false on failure. */
  async function setControl(take: boolean): Promise<boolean> {
    if (takeControlBusy.value) return false
    takeControlBusy.value = true
    try {
      const change = take ? workspacesApi.takeDesktopControl : workspacesApi.releaseDesktopControl
      const control = await change(workspaceId.value, desktopViewerClientId)
      desktopStore.setControl(control.user_control, control.own_control)
      return true
    } catch (e: unknown) {
      // Not `error`: toolbars show it in place of the still-running viewer.
      notifications.error(
        take ? 'Could not take control' : 'Could not give control back',
        errorMessage(e, 'Try again.'),
      )
      return false
    } finally {
      takeControlBusy.value = false
    }
  }

  return {
    ...lifecycle,
    takeControlBusy,
    takeControl: () => setControl(true),
    releaseControl: () => setControl(false),
    ...createVmClipboard(workspaceId, state, notifications),
    ...createSocketListeners(workspaceId, state),
  }
}
