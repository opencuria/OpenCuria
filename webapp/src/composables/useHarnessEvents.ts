/**
 * Binds the workspace's harness Socket.IO events to the harness store: live
 * deltas, todos, queues, subtasks, run status and gates. A reconnect
 * reconciles the active session from REST.
 */
import { onEvent, onReconnect, subscribeToWorkspace } from '@/services/socket'
import { useHarnessStore } from '@/stores/harness'

export function useHarnessEvents(workspaceId: () => string) {
  const harness = useHarnessStore()
  const cleanupFns: (() => void)[] = []

  function reconcileActiveSession(): void {
    const sessionId = harness.activeSessionId
    if (!sessionId) return
    void harness.fetchSessions(workspaceId()).then(() => {
      if (harness.activeSessionId !== sessionId) return
      const latest = harness.sessions.find((item) => item.id === sessionId)
      if (latest) {
        harness.handleSessionStatus(sessionId, latest.status)
        refreshSessionDetails(sessionId)
      }
    })
  }

  function refreshSessionDetails(sessionId: string): void {
    void harness.fetchParts(sessionId)
    void harness.fetchTodos(sessionId)
    // Pending permission/question state is authoritative in parts responses.
  }

  function setupSocketListeners(): void {
    cleanupFns.push(subscribeToWorkspace(workspaceId()))
    cleanupFns.push(
      onReconnect(() => {
        reconcileActiveSession()
      }),
    )

    cleanupFns.push(
      onEvent('harness.part_updated', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handlePartUpdated(data.session_id, data.delta, {
            step: data.step,
            partId: data.part_id,
            partPosition: data.part_position,
            messageId: data.message_id,
          })
          if (data.delta?.compaction) {
            void harness.fetchParts(data.session_id)
          }
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.todo_updated', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleTodoUpdated(data.session_id, data.todos)
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.steer_queue', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleSteerQueue(data.session_id, data.steers)
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.scheduled_messages', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleScheduledMessages(data.session_id, data.messages)
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.subtask_started', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleSubtaskStarted(data.session_id, {
            subtask_id: data.subtask_id,
            agent: data.agent,
            description: data.description,
            part_id: data.part_id,
            part_position: data.part_position,
            child_session_id: data.child_session_id,
            model: data.model,
            reasoning_effort: data.reasoning_effort,
            message_id: data.message_id,
          })
          if (data.child_session_id) {
            // Same-workspace refresh must not flash the skeleton over the
            // parent chat: `fetchSessions` only sets `loading` on the true
            // initial load (store-level guard), and the container hides the
            // skeleton while messages exist.
            void harness.fetchSessions(workspaceId())
            void harness.fetchParts(data.child_session_id)
          }
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.subtask_finished', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleSubtaskFinished(data.session_id, {
            subtask_id: data.subtask_id,
            agent: data.agent,
            status: data.status,
            summary: data.summary,
            child_session_id: data.child_session_id,
            message_id: data.message_id,
          })
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.session_status', (data) => {
        if (data.workspace_id === workspaceId()) {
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
      }),
    )

    cleanupFns.push(
      onEvent('harness.session_summary', (data) => {
        if (data.workspace_id === workspaceId()) {
          harness.handleSessionSummary(data.session_id, data.summary)
        }
      }),
    )

    cleanupFns.push(
      onEvent('harness.permission_required', (data) => {
        if (data.workspace_id === workspaceId()) {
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
      }),
    )

    cleanupFns.push(
      onEvent('harness.question_required', (data) => {
        if (data.workspace_id === workspaceId()) {
          if (!data.request_id) return
          if (data.status && data.status !== 'pending') {
            harness.handleQuestionResolved(data.request_id, data.status)
            return
          }
          harness.handleQuestionRequired({
            request_id: data.request_id,
            session_id: data.session_id,
            workspace_id: data.workspace_id,
            questions: data.questions ?? [],
            call_id: data.call_id,
            status: 'pending',
            agent_name: data.agent_name,
          })
        }
      }),
    )
  }

  function cleanupSocket(): void {
    for (const fn of cleanupFns.splice(0)) fn()
  }

  return { connect: setupSocketListeners, disconnect: cleanupSocket }
}
