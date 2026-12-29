/** Realtime harness events applied to the open workspace's chats. */

import type {
  HarnessMessage,
  HarnessPartUpdatedEvent,
  HarnessPermissionRequiredEvent,
  HarnessQuestionRequiredEvent,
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
import { missedLength } from "@opencuria/chat-core/streamedOutput";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { cloneTodo, freezeMessages } from "./chatSnapshot";
import type { ChatControllerOptions, SessionEvent } from "./chatStore";
import { ChatSync } from "./chatSync";

/** Realtime events whose state a timeline snapshot also carries. */
const SNAPSHOT_EVENTS = [
  "harness.part_updated",
  "harness.todo_updated",
  "harness.subtask_started",
  "harness.subtask_finished",
  "harness.session_status",
  "harness.permission_required",
  "harness.question_required",
  "harness.steer_queue",
  "harness.scheduled_messages",
] as const;

/** How much of the event's streamed text got lost on the way so far. */
function missedText(
  message: HarnessMessage | undefined,
  { part_id }: HarnessPartUpdatedEvent,
): number {
  return missedLength(message?.parts.find((part) => part.id === part_id));
}

/** A running turn shows its session's model and effort until it has its own. */
function inheritRunSettings(
  target: HarnessMessage,
  session: HarnessSession | undefined,
): void {
  if (!target.model && session?.model) target.model = session.model;
  if (!target.reasoning_effort && session?.reasoning_effort)
    target.reasoning_effort = session.reasoning_effort;
}

/** The assistant message of a turn that has not completed yet. */
function isRunningAssistant(message: HarnessMessage): boolean {
  return message.role === "assistant" && message.completed_at == null;
}

/** A started run's model and effort; the session's when the event has none. */
function applyRunSettings(
  target: HarnessMessage,
  event: HarnessSessionStatusEvent,
  session: HarnessSession | undefined,
): void {
  if (event.model) target.model = event.model;
  else if (!target.model && session?.model) target.model = session.model;
  target.reasoning_effort = event.reasoning_effort;
}

/**
 * The session row after a status event; a started run marks it read. The
 * event names the run's model: a chat stored without a model ran on its
 * agent's default and keeps following it.
 */
function sessionWithStatus(
  session: HarnessSession,
  event: HarnessSessionStatusEvent,
): HarnessSession {
  return {
    ...session,
    status: event.status,
    ...(event.model && session.model ? { model: event.model } : {}),
    reasoning_effort: event.reasoning_effort,
    ...(!session.manual_unread && event.status === "busy"
      ? { unread: false }
      : {}),
  };
}

/** What the event changes of a chat that is not listed yet, and so not open. */
function unlistedStatus({
  status,
}: HarnessSessionStatusEvent): Partial<HarnessSession> {
  return { status, unread: status === "idle" };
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
      on("connect", () => {
        this.setConnected(true);
      }),
      on("disconnect", () => {
        this.setConnected(false);
      }),
      this.client.realtime.onReconnect(() => {
        void this.refresh().catch(() => undefined);
      }),
      on("harness.part_updated", (event) => {
        this.onPartUpdated(event);
      }),
      on("harness.todo_updated", (event) => {
        this.onTodoUpdated(event);
      }),
      on("harness.subtask_started", (event) => {
        this.onSubtaskStarted(event);
      }),
      on("harness.subtask_finished", (event) => {
        this.onSubtaskFinished(event);
      }),
      on("harness.session_status", (event) => {
        this.onSessionStatus(event);
      }),
      on("harness.permission_required", (event) => {
        this.onPermissionRequired(event);
      }),
      on("harness.question_required", (event) => {
        this.onQuestionRequired(event);
      }),
      on("harness.steer_queue", (event) => {
        this.onSteerQueue(event);
      }),
      on("harness.scheduled_messages", (event) => {
        this.onScheduledMessages(event);
      }),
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
    const found = current[index];
    if (found) next[index] = cloneMessage(found);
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

  /**
   * The event belongs to this workspace and not to a turn an edit replaced:
   * a late event of a replaced turn must not bring it back.
   */
  private acceptsTurnEvent(event: SessionEvent & { message_id?: string }) {
    return (
      this.ownsEvent(event) &&
      !this.timeline.isDiscarded(event.session_id, event.message_id)
    );
  }

  /** The copied messages and the event's own message, for a subtask event. */
  private subtaskEventMessages(event: SessionEvent & { message_id: string }): {
    messages: HarnessMessage[];
    message: HarnessMessage | undefined;
  } | null {
    if (!this.acceptsTurnEvent(event)) return null;
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const message = messages.find((row) => row.id === event.message_id);
    return { messages, message };
  }

  /**
   * Reload the session's timeline when it is part of the open chat; a failure
   * is reported there.
   */
  protected async refreshLineageTimeline(sessionId: string): Promise<void> {
    const context = this.captureSelection();
    if (context && this.isInActiveLineage(sessionId))
      await this.fetchTimeline(sessionId, context, true).catch(() => undefined);
  }

  private sessionById(sessionId: string): HarnessSession | undefined {
    return this.sessions.find((item) => item.id === sessionId);
  }

  private onPartUpdated(data: HarnessPartUpdatedEvent): void {
    if (!this.acceptsTurnEvent(data)) return;
    const current = this.messagesBySession.get(data.session_id) ?? [];
    const matching = current.find((message) => message.id === data.message_id);
    if (matching && !isRunningAssistant(matching)) return;
    const messages = applyPartDeltaImmutable(
      current,
      data.session_id,
      data.delta,
      {
        step: data.step,
        partId: data.part_id,
        partPosition: data.part_position,
        textOffset: data.text_offset,
        messageId: data.message_id,
      },
    );
    const assistant = messages.find(
      (message) => message.id === data.message_id,
    );
    if (assistant && isRunningAssistant(assistant))
      inheritRunSettings(assistant, this.sessionById(data.session_id));
    this.commitEventMessages(data.session_id, messages);
    // Text got lost on the way; a snapshot has it (that of reasoning it leaves out).
    const lost =
      Boolean(data.delta.text) &&
      missedText(assistant, data) > missedText(matching, data);
    if (data.delta.compaction || lost)
      void this.refreshLineageTimeline(data.session_id);
  }

  private onTodoUpdated(event: HarnessTodoUpdatedEvent): void {
    if (!this.ownsEvent(event)) return;
    this.todosBySession.set(
      event.session_id,
      applyTodoUpdate({ todos: event.todos }).map(cloneTodo),
    );
    this.publish();
  }

  private onSubtaskStarted(event: HarnessSubtaskStartedEvent): void {
    const prepared = this.subtaskEventMessages(event);
    if (!prepared) return;
    const { messages, message } = prepared;
    const target =
      message?.role === "assistant"
        ? message
        : routeAssistantMessage(messages, event.session_id, event.message_id);
    applySubtaskStarted(target, event.session_id, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    target.parts = sortHarnessParts(target.parts);
    inheritRunSettings(target, this.sessionById(event.session_id));
    this.commitEventMessages(event.session_id, messages);
    if (event.child_session_id)
      this.followChildSession(event.session_id, event.child_session_id);
  }

  /**
   * A subtask announced its chat: trust it before the session list has it,
   * refresh the list and load the child when it belongs to the open chat.
   */
  private followChildSession(parentId: string, childId: string): void {
    this.trustedChildSessionIds.add(childId);
    const shouldLoadChild = this.isInActiveLineage(parentId);
    void this.refresh()
      .then(async () => {
        const context = this.captureSelection();
        if (
          shouldLoadChild &&
          context &&
          this.isInActiveLineage(parentId) &&
          this.sessions.some((session) => session.id === childId)
        )
          await this.fetchTimeline(childId, context);
      })
      .catch(() => undefined);
  }

  private onSubtaskFinished(event: HarnessSubtaskFinishedEvent): void {
    const prepared = this.subtaskEventMessages(event);
    if (!prepared?.message || !isRunningAssistant(prepared.message)) return;
    applySubtaskFinished(prepared.message, {
      ...event,
      workspace_id: this.workspaceId ?? event.workspace_id,
    });
    this.commitEventMessages(event.session_id, prepared.messages);
  }

  private onSessionStatus(event: HarnessSessionStatusEvent): void {
    // The stopped run's late "idle" must not end the edit's new run.
    if (!this.acceptsTurnEvent(event)) return;
    const session = this.sessionById(event.session_id);
    if (session)
      this.replaceSession(event.session_id, sessionWithStatus(session, event));
    else this.unlistedChanges.set(event.session_id, unlistedStatus(event));
    this.bumpSessionRevision(event.session_id);
    if (event.status === "busy") {
      if (event.message_id) this.startTurn(event, event.message_id, session);
      this.publish();
      return;
    }
    this.finishTurn(event);
  }

  /** A run started: its assistant message exists and shows the run's settings. */
  private startTurn(
    event: HarnessSessionStatusEvent,
    messageId: string,
    session: HarnessSession | undefined,
  ): void {
    const messages = this.prepareEventMessages(event.session_id, messageId);
    const unknownTurn = Boolean(
      event.user_message_id &&
      !messages.some((message) => message.id === event.user_message_id) &&
      !this.turnRequestInFlight(event.session_id),
    );
    ensureBusyAssistant(
      messages,
      event.session_id,
      messageId,
      event.user_message_id,
    );
    // A run this client did not ask for (a steer follow-up, a scheduled
    // message, another device) brings a user message to load.
    if (unknownTurn) void this.refreshLineageTimeline(event.session_id);
    const target = messages.find((message) => message.id === messageId);
    if (target?.role === "assistant") applyRunSettings(target, event, session);
    this.messagesBySession.set(event.session_id, freezeMessages(messages));
    this.touchTranscript(event.session_id);
  }

  /** A run ended: its message completes, the chat turns unread and reloads. */
  private finishTurn(event: HarnessSessionStatusEvent): void {
    const messages = this.prepareEventMessages(
      event.session_id,
      event.message_id,
    );
    const target = event.message_id
      ? messages.find((message) => message.id === event.message_id)
      : messages.findLast(isRunningAssistant);
    if (target && isRunningAssistant(target))
      target.completed_at = new Date().toISOString();
    this.messagesBySession.set(event.session_id, freezeMessages(messages));
    this.touchTranscript(event.session_id, true);
    const latest = this.sessionById(event.session_id);
    const marksUnread = Boolean(latest && !latest.manual_unread);
    if (latest && marksUnread) {
      this.replaceSession(event.session_id, { ...latest, unread: true });
      this.bumpSessionRevision(event.session_id);
    }
    this.publish();
    void this.refreshLineageTimeline(event.session_id);
    if (this.activeSessionId === event.session_id && marksUnread)
      this.maybeMarkRead(event.session_id);
  }

  private onSteerQueue(event: HarnessSteerQueueEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setSteers(event.session_id, event.steers);
    this.settleQueued(event);
  }

  private onScheduledMessages(event: HarnessScheduledMessagesEvent): void {
    if (!this.ownsEvent(event)) return;
    this.setScheduled(event.session_id, event.messages);
    this.settleQueued(event);
  }

  /** A queue changed: messages arrived in it or left it. */
  private settleQueued(
    event: HarnessSteerQueueEvent | HarnessScheduledMessagesEvent,
  ): void {
    this.settleSent(event.session_id, event.workspace_id);
    this.settleWithdrawn(event.session_id);
  }

  /** The chat tells what became of messages taken out of its queues. */
  protected settleWithdrawn(sessionId: string): void {
    if (this.withdrawn.waits(sessionId))
      void this.refreshLineageTimeline(sessionId);
  }

  private onPermissionRequired(event: HarnessPermissionRequiredEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if ("decision" in event) {
      this.settledGates.add(event.request_id);
      this.permissionsById.delete(event.request_id);
      this.publish();
      return;
    }
    this.permissionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      tool: event.tool,
      pattern: event.pattern,
      title: event.title,
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name,
    });
    this.publish();
  }

  private onQuestionRequired(event: HarnessQuestionRequiredEvent): void {
    if (!this.eventMayBelongToWorkspace(event) || !event.request_id) return;
    if (event.status !== "pending") {
      this.settledGates.add(event.request_id);
      this.questionsById.delete(event.request_id);
      this.publish();
      return;
    }
    this.questionsById.set(event.request_id, {
      request_id: event.request_id,
      session_id: event.session_id,
      workspace_id: event.workspace_id,
      questions: event.questions.map((question) => ({ ...question })),
      call_id: event.call_id,
      status: "pending",
      agent_name: event.agent_name,
    });
    this.publish();
  }
}
