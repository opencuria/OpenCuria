/**
 * Binds the workspace's harness Socket.IO events to the harness store: live
 * deltas, todos, queues, subtasks, run status and gates. A reconnect
 * reconciles the session list and the active session from REST. A finished
 * `preview_show` call opens its web preview and points at the element.
 */
import type {
  HarnessPermissionRequired,
  HarnessQuestionRequired,
  HarnessSessionStatus,
  HarnessSubtaskStarted,
  ServerEvents,
} from '@opencuria/chat-core/generated/realtimeFrontend'
import type { HarnessPartDelta } from '@opencuria/chat-core/harness'
import { previewShowRequest } from '@/lib/previewShow'
import { onEvent, onReconnect, subscribeToWorkspace } from '@/services/socket'
import { useHarnessStore } from '@/stores/harness'
import { usePreviewsStore } from '@/stores/previews'
import { useSidePanelStore } from '@/stores/sidePanel'

type HarnessStore = ReturnType<typeof useHarnessStore>
/** The server events that belong to one workspace. */
type WorkspaceEventName = {
  [E in keyof ServerEvents]: ServerEvents[E] extends { workspace_id: string } ? E : never
}[keyof ServerEvents]

function onSubtaskStarted(
  harness: HarnessStore,
  workspaceId: string,
  data: HarnessSubtaskStarted,
): void {
  harness.handleSubtaskStarted(data.session_id, data)
  if (!data.child_session_id) return
  // Same-workspace refresh must not flash the skeleton over the parent chat:
  // `fetchSessions` only sets `loading` on the true initial load (store-level
  // guard), and the container hides the skeleton while messages exist.
  // Afresh: a list from before the subtask does not have its chat.
  void harness.fetchSessions(workspaceId, true)
  void harness.fetchParts(data.child_session_id)
}

function onSessionStatus(harness: HarnessStore, data: HarnessSessionStatus): void {
  harness.handleSessionStatus(data.session_id, data.status, {
    model: data.model,
    reasoning_effort: data.reasoning_effort,
    message_id: data.message_id,
    user_message_id: data.user_message_id,
  })
  if (data.status === 'busy' && data.user_message_id) {
    // A run opened by the server (queued steer follow-up) brings a user
    // message this client has not loaded yet.
    void harness.ensureUserTurnLoaded(data.session_id, data.user_message_id)
  }
  if (data.status === 'idle') {
    void harness.refreshPartsAfterIdle(data.session_id)
    void harness.fetchTodos(data.session_id)
  }
}

/** The agent shows an element of a web preview: open it next to the chat. */
function showPreviewElement(workspaceId: string, delta: HarnessPartDelta): void {
  const request = previewShowRequest(delta)
  if (!request) return
  usePreviewsStore().show(workspaceId, request)
  useSidePanelStore().open('preview')
}

function onPermission(harness: HarnessStore, data: HarnessPermissionRequired): void {
  if (!data.request_id) return
  if ('decision' in data) {
    harness.handlePermissionResolved(data.request_id, data.decision)
    return
  }
  harness.handlePermissionRequired({
    request_id: data.request_id,
    session_id: data.session_id,
    workspace_id: data.workspace_id,
    tool: data.tool,
    pattern: data.pattern,
    title: data.title,
    call_id: data.call_id,
    agent_name: data.agent_name,
  })
}

function onQuestion(harness: HarnessStore, data: HarnessQuestionRequired): void {
  if (!data.request_id) return
  if (data.status !== 'pending') {
    harness.handleQuestionResolved(data.request_id, data.status)
    return
  }
  harness.handleQuestionRequired({
    request_id: data.request_id,
    session_id: data.session_id,
    workspace_id: data.workspace_id,
    questions: data.questions,
    call_id: data.call_id,
    status: 'pending',
    agent_name: data.agent_name,
  })
}

export function useHarnessEvents(workspaceId: () => string) {
  const harness = useHarnessStore()
  const cleanupFns: (() => void)[] = []

  function reconcile(): void {
    const sessionId = harness.activeSessionId
    // Both afresh: a load from before the interruption may end before what was missed.
    // The list also without an open chat: the next one opens with the status it has there.
    void harness.fetchSessions(workspaceId(), true).then(() => {
      if (!sessionId || harness.activeSessionId !== sessionId) return
      const latest = harness.sessions.find((item) => item.id === sessionId)
      if (!latest) return
      harness.handleSessionStatus(sessionId, latest.status)
      void harness.fetchParts(sessionId, true, true)
      void harness.fetchTodos(sessionId)
      // Pending permission/question state is authoritative in parts responses.
    })
  }

  /** Follow `event` for this workspace only. */
  function listen<E extends WorkspaceEventName>(
    event: E,
    handle: (data: ServerEvents[E]) => void,
  ): () => void {
    return onEvent(event, (data) => {
      if (data.workspace_id === workspaceId()) handle(data)
    })
  }

  function setupSocketListeners(): void {
    cleanupFns.push(
      subscribeToWorkspace(workspaceId()),
      onReconnect(reconcile),
      listen('harness.part_updated', (data) => {
        harness.handlePartUpdated(data.session_id, data.delta, {
          step: data.step,
          partId: data.part_id,
          partPosition: data.part_position,
          textOffset: data.text_offset,
          messageId: data.message_id,
        })
        if (data.delta.compaction) void harness.fetchParts(data.session_id)
        showPreviewElement(workspaceId(), data.delta)
      }),
      listen('harness.todo_updated', (data) => {
        harness.handleTodoUpdated(data.session_id, data.todos)
      }),
      listen('harness.steer_queue', (data) => {
        harness.handleSteerQueue(data.session_id, data.steers)
      }),
      listen('harness.scheduled_messages', (data) => {
        harness.handleScheduledMessages(data.session_id, data.messages)
      }),
      listen('harness.subtask_started', (data) => {
        onSubtaskStarted(harness, workspaceId(), data)
      }),
      listen('harness.subtask_finished', (data) => {
        harness.handleSubtaskFinished(data.session_id, data)
      }),
      listen('harness.session_status', (data) => {
        onSessionStatus(harness, data)
      }),
      listen('harness.session_summary', (data) => {
        harness.handleSessionSummary(data.session_id, data.summary)
      }),
      listen('harness.permission_required', (data) => {
        onPermission(harness, data)
      }),
      listen('harness.question_required', (data) => {
        onQuestion(harness, data)
      }),
    )
  }

  function cleanupSocket(): void {
    for (const fn of cleanupFns.splice(0)) fn()
  }

  return { connect: setupSocketListeners, disconnect: cleanupSocket }
}
