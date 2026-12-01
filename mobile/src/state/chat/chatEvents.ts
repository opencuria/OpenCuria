/** Realtime harness events applied to the open workspace's chats. */

import type {
  HarnessMessage,
  HarnessPartUpdatedEvent,
  HarnessPermissionRequiredEvent,
  HarnessPermissionResolvedEvent,
  HarnessQuestionRequiredEvent,
  HarnessQuestionResolvedEvent,
  HarnessScheduledMessagesEvent,
  HarnessSession,
  HarnessSessionStatusEvent,
  HarnessSteerQueueEvent,
  HarnessSubtaskFinishedEvent,
  HarnessSubtaskStartedEvent,
  HarnessTodoUpdatedEvent,
} from "@opencuria/chat-core/harness";
import {
  applyPartDeltaImmutable,
  applySubtaskFinished,
  applySubtaskStarted,
  applyTodoUpdate,
  ensureBusyAssistant,
  routeAssistantMessage,
} from "@opencuria/chat-core/harnessReducer";
import {
  cloneMessage,
  sortHarnessParts,
} from "@opencuria/chat-core/harnessSnapshots";
import { type OpenCuriaClient } from "@opencuria/client/client";
import { cloneTodo, freezeMessages } from "./chatSnapshot";
import type { ChatControllerOptions } from "./chatStore";
import { ChatSync } from "./chatSync";

/** Realtime events whose state a timeline snapshot also carries. */
const SNAPSHOT_EVENTS = [
  "harness.part_updated",
  "harness.todo_updated",
  "harness.subtask_started",
  "harness.subtask_finished",
  "harness.session_status",
  "harness.permission_required",
  "harness.permission_resolved",
  "harness.question_required",
  "harness.question_resolved",
  "harness.steer_queue",
  "harness.scheduled_messages",
] as const;

/** A running turn shows its session's model and effort until it has its own. */
function inheritRunSettings(
  target: HarnessMessage,
  session: HarnessSession | undefined,
): void {
  if (!target.model && session?.model) target.model = session.model;
  if (!target.reasoning_effort && session?.reasoning_effort)
    target.reasoning_effort = session.reasoning_effort;
}

/** Realtime handling of `ChatController`; see `chatController.ts`. */
export abstract class ChatEvents extends ChatSync {
  constructor(client: OpenCuriaClient, options: ChatControllerOptions = {}) {
    super(client, options);
    this.bindRealtime();
  }

  private bindRealtime(): void {
    const on = this.client.realtime.on.bind(this.client.realtime);
    this.detachRealtime.push(
      on("connect", () => this.setConnected(true)),
      on("disconnect", () => this.setConnected(false)),
      this.client.realtime.onReconnect(() => {
        void this.refresh().catch(() => undefined);
      }),
      on("harness.part_updated", (event) => this.onPartUpdated(event)),
      on("harness.todo_updated", (event) => this.onTodoUpdated(event)),
      on("harness.subtask_started", (event) => this.onSubtaskStarted(event)),
      on("harness.subtask_finished", (event) => this.onSubtaskFinished(event)),
      on("harness.session_status", (event) => this.onSessionStatus(event)),
      on("harness.permission_required", (event) =>
        this.onPermissionRequired(event),
      ),
      on("harness.permission_resolved", (event) =>
        this.onPermissionResolved(event),
      ),
      on("harness.question_required", (event) =>
        this.onQuestionRequired(event),
      ),
      on("harness.question_resolved", (event) =>
        this.onQuestionResolved(event),
      ),
      on("harness.steer_queue", (event) => this.onSteerQueue(event)),
      on("harness.scheduled_messages", (event) =>
        this.onScheduledMessages(event),
      ),
      on("harness.conversations_changed", (event) => {
        if (event.workspace_id === this.workspaceId)
          void this.refresh().catch(() => undefined);
      }),
      ...SNAPSHOT_EVENTS.map((name) =>
        on(name, () => {
          this.snapshotEvents += 1;
        }),
      ),
    );
  }

  /** Find/create an event message in a copied messages array. */
  private prepareEventMessages(
    sessionId: string,
    messageId?: string,
  ): HarnessMessage[] {
    const current = this.messagesBySession.get(sessionId) ?? [];
    const next = [...current];
    const index = messageId
      ? current.findIndex((message) => message.id === messageId)
      : current.findIndex(
          (message, at) =>
            at === current.length - 1 &&
            message.role === "assistant" &&
            message.completed_at == null,
        );
    if (index >= 0) next[index] = cloneMessage(current[index]!);
    else if (!messageId) {
      const prior = current[current.length - 1];
      if (prior?.role === "assistant" && prior.completed_at != null)
        next[next.length - 1] = cloneMessage(prior);
    }
    return next;
  }

  private commitEventMessages(
    sessionId: string,
    messages: HarnessMessage[],
  ): void {
    this.messagesBySession.set(sessionId, freezeMessages(messages));
    this.touchTranscript(sessionId);
    this.publish();
  }

  /** A late event of a turn an edit replaced; it must not bring it back. */
  private replacedTurn(sessionId: string, messageId?: string): boolean {
    return this.timeline.isDiscarded(sessionId, messageId);
  }

  private onPartUpdated(data: HarnessPartUpdatedEvent): void {
    if (
      !this.ownsEvent(data) ||
      this.replacedTurn(data.session_id, data.message_id)
    )
      return;
    const current = this.messagesBySession.get(data.session_id) ?? [];
    const matching = current.find((message) => message.id === data.message_id);
    if (
      matching &&
      (matching.role !== "assistant" || matching.completed_at != null)
    )
      return;
    const messages = applyPartDeltaImmutable(
      current,
      data.session_id,
      data.delta,
      {
        step: data.step,
        partId: data.part_id,
        partPosition: data.part_position,
        messageId: data.message_id,
      },
    );
    const session = this.sessions.find((item) => item.id === data.session_id);
    const assistant = messages.find(
      (message) => message.id === data.message_id,
    );
    if (assistant?.role === "assistant" && assistant.completed_at == null)
      inheritRunSettings(assistant, session);
    this.commitEventMessages(data.session_id, messages);
    if (data.delta.compaction && this.isInActiveLineage(data.session_id)) {
      const context = this.captureSelection();
      if (context)
        void this.fetchTimeline(data.session_id, context, true).catch(
          () => undefined,
        );
    }
  }

  private onTodoUpdated(event: HarnessTodoUpdatedEvent): void {
    if (!this.ownsEvent(event)) return;
    const current = this.todosBySession.get(event.session_id) ?? [];
    this.todosBySession.set(
      event.session_id,
      applyTodoUpdate(current, { todos: event.todos }).map(cloneTodo),
    );
    this.publish();
  }

  private onSubtaskStarted(event: HarnessSubtaskStartedEvent): void {
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const message = messages.find((row) => row.id === event.message_id);
    const target =
      message?.role === "assistant"
        ? message
        : routeAssistantMessage(messages, event.session_id, event.message_id);
    applySubtaskStarted(target, event.session_id, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    target.parts = sortHarnessParts(target.parts);
    inheritRunSettings(
      target,
      this.sessions.find((item) => item.id === event.session_id),
    );
    this.commitEventMessages(event.session_id, messages);
    if (event.child_session_id) {
      this.trustedChildSessionIds.add(event.child_session_id);
      const shouldLoadChild = this.isInActiveLineage(event.session_id);
      void this.refresh()
        .then(() => {
          const context = this.captureSelection();
          if (
            shouldLoadChild &&
            context &&
            this.isInActiveLineage(event.session_id) &&
            this.sessions.some(
              (session) => session.id === event.child_session_id,
            )
          ) {
            return this.fetchTimeline(event.child_session_id!, context);
          }
        })
        .catch(() => undefined);
    }
  }

  private onSubtaskFinished(event: HarnessSubtaskFinishedEvent): void {
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const message = messages.find((row) => row.id === event.message_id);
    if (
      !message ||
      message.role !== "assistant" ||
      message.completed_at != null
    )
      return;
    applySubtaskFinished(message, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    this.commitEventMessages(event.session_id, messages);
  }

  private onSessionStatus(event: HarnessSessionStatusEvent): void {
    // The stopped run's late "idle" must not end the edit's new run.
    if (
      !this.ownsEvent(event) ||
      this.replacedTurn(event.session_id, event.message_id)
    )
      return;
    const session = this.sessions.find((item) => item.id === event.session_id);
    if (session) {
      const next = {
        ...session,
        status: event.status,
        ...(event.model ? { model: event.model } : {}),
        ...(event.reasoning_effort !== undefined
          ? { reasoning_effort: event.reasoning_effort }
          : {}),
        ...(!session.manual_unread && event.status === "busy"
          ? { unread: false }
          : {}),
      };
      this.replaceSession(event.session_id, next);
      this.bumpSessionRevision(event.session_id);
    }
    if (event.status === "busy") {
      if (event.message_id) {
        const messages = this.prepareEventMessages(
          event.session_id,
          event.message_id,
        );
        const unknownTurn = Boolean(
          event.user_message_id &&
          !messages.some((message) => message.id === event.user_message_id) &&
          !this.turnRequestInFlight(event.session_id),
        );
        ensureBusyAssistant(
          messages,
          event.session_id,
          event.message_id,
          event.user_message_id,
        );
        if (unknownTurn && this.isInActiveLineage(event.session_id)) {
          // A run this client did not ask for (a steer follow-up, a scheduled
          // message, another device) brings a user message to load.
          const context = this.captureSelection();
          if (context)
            void this.fetchTimeline(event.session_id, context, true).catch(
              () => undefined,
            );
        }
        const target = messages.find(
          (message) => message.id === event.message_id,
        );
        if (target && target.role === "assistant") {
          if (event.model) target.model = event.model;
          else if (!target.model && session?.model)
            target.model = session.model;
          if (event.reasoning_effort !== undefined)
            target.reasoning_effort = event.reasoning_effort;
          else if (!target.reasoning_effort && session?.reasoning_effort)
            target.reasoning_effort = session.reasoning_effort;
        }
        this.messagesBySession.set(event.session_id, freezeMessages(messages));
        this.touchTranscript(event.session_id);
      }
      this.publish();
      return;
    }

    if (event.status === "idle") {
      const messages = this.prepareEventMessages(
        event.session_id,
        event.message_id,
      );
      const target = event.message_id
        ? messages.find((message) => message.id === event.message_id)
        : [...messages]
            .reverse()
            .find(
              (message) =>
                message.role === "assistant" && message.completed_at == null,
            );
      if (target?.role === "assistant" && target.completed_at == null)
        target.completed_at = new Date().toISOString();
      this.messagesBySession.set(event.session_id, freezeMessages(messages));
      this.touchTranscript(event.session_id, true);
      const latest = this.sessions.find((item) => item.id === event.session_id);
      if (latest && !latest.manual_unread) {
        this.replaceSession(event.session_id, { ...latest, unread: true });
        this.bumpSessionRevision(event.session_id);
      }
      this.publish();
      const context = this.captureSelection();
      if (context && this.isInActiveLineage(event.session_id)) {
        void this.fetchTimeline(event.session_id, context, true).catch(
          () => undefined,
        );
      }
      if (
        this.activeSessionId === event.session_id &&
        latest &&
        !latest.manual_unread
      ) {
        this.maybeMarkRead(event.session_id);
      }
      return;
    }
    this.publish();
  }

  private onSteerQueue(event: HarnessSteerQueueEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setSteers(event.session_id, event.steers ?? []);
  }

  private onScheduledMessages(event: HarnessScheduledMessagesEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setScheduled(event.session_id, event.messages ?? []);
  }

  private onPermissionRequired(event: HarnessPermissionRequiredEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if (event.decision) {
      this.permissionsById.delete(event.request_id);
      this.publish();
      return;
    }
    const session = this.sessions.find((item) => item.id === event.session_id);
    this.permissionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      tool: event.tool,
      pattern: event.pattern,
      title: event.title,
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name ?? session?.agent_name,
    });
    this.publish();
  }

  private onPermissionResolved(event: HarnessPermissionResolvedEvent): void {
    if (!this.eventMayBelongToWorkspace(event)) return;
    this.permissionsById.delete(event.request_id);
    this.publish();
  }

  private onQuestionRequired(event: HarnessQuestionRequiredEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if (event.status && event.status !== "pending") {
      this.questionsById.delete(event.request_id);
      this.publish();
      return;
    }
    const session = this.sessions.find((item) => item.id === event.session_id);
    this.questionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      questions: (event.questions ?? []).map((question) => ({ ...question })),
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name ?? session?.agent_name,
    });
    this.publish();
  }

  private onQuestionResolved(event: HarnessQuestionResolvedEvent): void {
    if (!this.eventMayBelongToWorkspace(event)) return;
    this.questionsById.delete(event.request_id);
    this.publish();
  }
}
