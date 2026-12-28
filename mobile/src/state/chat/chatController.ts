/**
 * Framework-neutral owner for one mobile harness chat view. It is built in
 * layers, each extending the one before: `chatStore` (state, snapshot,
 * selection guards), `chatSync` (opening, refreshing, read markers),
 * `chatEvents` (realtime), `chatTurns` (runs) and this file (queued and
 * scheduled messages, gates, notices, renaming and deleting).
 */

import {
  isGone,
  isNoActiveRun,
  isRefused,
  unlessSent,
} from "@opencuria/client/api";
import {
  harnessMessageIn,
  type HarnessPermissionResponse,
  type HarnessScheduledMessage,
  type HarnessSession,
  type HarnessSteer,
} from "@opencuria/chat-core/harness";
import { hasDeliveredSteer } from "@opencuria/chat-core/harnessReducer";
import { assertHarnessSessionSelection } from "@opencuria/chat-core/harnessModels";
import { cloneMessage } from "@opencuria/chat-core/harnessSnapshots";
import type {
  ScheduledTask,
  ScheduledTaskInput,
} from "@opencuria/chat-core/scheduledTasks";
import { newChatOf } from "@opencuria/chat-core/unsentMessages";
import type { QueuedMessage } from "@opencuria/chat-core/withdrawnMessages";
import { freezeMessages, type ChatRunOptions } from "./chatSnapshot";
import type { SelectionContext } from "./chatStore";
import { ChatTurns } from "./chatTurns";

/**
 * Stateful harness controller bound to an authenticated shared client.
 * The parent owns workspace navigation, auth, and native foreground events.
 */
export class ChatController extends ChatTurns {
  /**
   * Stop the running turn. The server drops queued steers with it; what the run
   * did not take goes back to the chat's draft.
   */
  async stop(sessionId = this.activeSessionId): Promise<void> {
    const context = this.captureSelection();
    if (!sessionId || !context) return;
    const ended = this.withdrawn.beginStop(
      sessionId,
      this.steersBySession.get(sessionId) ?? [],
    );
    try {
      const stopped = await this.client.harness.abort(sessionId);
      if (this.workspaceIsCurrent(context)) {
        this.upsertSession(stopped);
        this.setSteers(sessionId, []);
      }
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to stop the run");
      // The server may have stopped it all the same.
      ended("unknown");
      this.settleWithdrawn(sessionId);
      throw error;
    }
    ended("unknown");
    await this.refreshLineageTimeline(sessionId);
  }

  /**
   * Send a message into the running turn ("steering") with the skills of
   * `options`. The server queues it for the turn's next step; when the run
   * already ended it is sent as a regular turn with all `options` instead.
   * Rejects with `no_active_run` when the user stopped the run meanwhile.
   */
  async steer(prompt: string, options: ChatRunOptions = {}): Promise<void> {
    const { sessionId, context } = this.openChatFor(
      prompt,
      "Open a running chat before steering it",
    );
    const revision = this.steerRevisions.get(sessionId) ?? 0;
    const stop = this.withdrawn.watchStop(sessionId);
    const message = {
      kind: "steer" as const,
      sessionId,
      input: harnessMessageIn(prompt, options),
    };
    const steer = await this.outbox.deliver(
      this.messageServer,
      message,
      async (delivery) => {
        try {
          const queued = await delivery.steer(message);
          if (!queued) await this.reconcileSent(sessionId);
          return queued;
        } catch (error) {
          if (!isNoActiveRun(error) || stop.isStopped()) throw error;
        }
        // The same message, now as a regular turn.
        const turn = { ...context, sessionId, prompt, options };
        await this.sendTurn(turn, () => this.deliverTurn(turn, delivery));
        return null;
      },
      options.onNoted,
    );
    // The socket snapshot normally lands first; only fill the gap.
    if (
      steer &&
      this.selectionIsCurrent(context) &&
      revision === (this.steerRevisions.get(sessionId) ?? 0)
    )
      this.addMissingSteer(sessionId, steer);
    if (steer) stop.queued(steer);
    this.settleWithdrawn(sessionId);
  }

  /**
   * Send what an earlier process of the app or sign-in left on its way;
   * `onFailed` gets the reason of each message that did not get through,
   * `onAccepted` the chat each other one runs in and the model it asked for.
   */
  async resumeMessages(
    onFailed: (error: unknown) => void,
    onAccepted?: (chat: HarnessSession, model: string) => void,
  ): Promise<void> {
    await this.outbox.resume(this.messageServer, onFailed, onAccepted);
  }

  /**
   * The open chat and its selection for a prompt sent into it; throws when
   * the controller is gone, the prompt is empty or no chat is open.
   */
  private openChatFor(
    prompt: string,
    noChat: string,
  ): { sessionId: string; context: SelectionContext } {
    this.assertLive();
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const sessionId = this.activeSessionId;
    const context = this.captureSelection();
    if (!sessionId || !context) throw new Error(noChat);
    return { sessionId, context };
  }

  /** Queue a steer the server accepted unless it is queued or delivered. */
  private addMissingSteer(sessionId: string, steer: HarnessSteer): void {
    const queue = this.steersBySession.get(sessionId) ?? [];
    const known =
      queue.some((item) => item.id === steer.id) ||
      hasDeliveredSteer(this.messagesBySession.get(sessionId) ?? [], steer.id);
    if (!known) this.setSteers(sessionId, [...queue, steer]);
  }

  /**
   * Withdraw a queued steer: its text goes back to the chat's draft unless the
   * run took it meanwhile.
   */
  async withdrawSteer(
    steerId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    await this.takeOut(sessionId, this.steersBySession, steerId, () =>
      this.client.harness.withdraw(sessionId, steerId),
    );
  }

  /** Take a message out of a queue of the chat to go on with its text. */
  private async takeOut(
    sessionId: string,
    queues: ReadonlyMap<string, readonly QueuedMessage[]>,
    messageId: string,
    request: () => Promise<QueuedMessage>,
  ): Promise<void> {
    const message = queues.get(sessionId)?.find(({ id }) => id === messageId);
    if (!message) return;
    const ended = this.withdrawn.begin(sessionId, [message]);
    try {
      await request();
    } catch (error) {
      ended(isRefused(error) ? "refused" : "unknown");
      // It was sent, or a request before this one took it out.
      if (isGone(error)) this.dropQueued(sessionId, messageId);
      this.settleWithdrawn(sessionId);
      if (isGone(error)) return;
      throw error;
    }
    ended("taken out");
    this.dropQueued(sessionId, messageId);
  }

  /** The message is no longer queued or scheduled. */
  private dropQueued(sessionId: string, messageId: string): void {
    const steers = this.steersBySession.get(sessionId) ?? [];
    if (steers.some((item) => item.id === messageId))
      this.setSteers(
        sessionId,
        steers.filter((item) => item.id !== messageId),
      );
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (scheduled.some((item) => item.id === messageId))
      this.setScheduled(
        sessionId,
        scheduled.filter((item) => item.id !== messageId),
      );
  }

  /**
   * Schedule a message for the open chat; it is sent at `sendAt`. Null when the
   * chat has it already: an earlier try reached the server without an answer.
   */
  async schedule(
    prompt: string,
    sendAt: Date,
    options: ChatRunOptions = {},
  ): Promise<HarnessScheduledMessage | null> {
    const { sessionId, context } = this.openChatFor(
      prompt,
      "Open a chat before scheduling a message",
    );
    const session = this.sessions.find((row) => row.id === sessionId);
    if (session) assertHarnessSessionSelection(session, options);
    const revision = this.scheduledRevisions.get(sessionId) ?? 0;
    const message = await this.outbox.schedule(
      this.messageServer,
      {
        ...{ chat: sessionId, prompt, skillIds: options.skillIds },
        onNoted: options.onNoted,
      },
      (id) =>
        unlessSent(
          this.client.harness.scheduleMessage(sessionId, {
            ...harnessMessageIn(prompt, options, id),
            send_at: sendAt.toISOString(),
          }),
        ),
    );
    if (!message) {
      await this.reconcileSent(sessionId);
      return null;
    }
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (
      this.selectionIsCurrent(context) &&
      revision === (this.scheduledRevisions.get(sessionId) ?? 0)
    )
      this.setScheduled(sessionId, [
        ...scheduled.filter((item) => item.id !== message.id),
        message,
      ]);
    return message;
  }

  /**
   * Schedule a new chat: a one-time task starts it with its first message. Null
   * when an earlier try started it already.
   */
  scheduleChat(
    task: ScheduledTaskInput,
    onNoted?: () => void,
  ): Promise<ScheduledTask | null> {
    return this.outbox.schedule(
      this.messageServer,
      {
        ...{ chat: newChatOf(task.workspace_id), prompt: task.prompt },
        ...{ skillIds: task.skill_ids, onNoted },
      },
      (id) =>
        unlessSent(
          this.client.scheduledTasks.create({
            ...task,
            ...(id === undefined ? {} : { client_message_id: id }),
          }),
        ),
    );
  }

  /** Move a scheduled message to another time (a failed one is retried then). */
  async reschedule(
    messageId: string,
    sendAt: Date,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const updated = await this.client.harness.rescheduleMessage(
      sessionId,
      messageId,
      sendAt.toISOString(),
    );
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (scheduled.some((item) => item.id === messageId))
      this.setScheduled(
        sessionId,
        scheduled.map((item) => (item.id === messageId ? updated : item)),
      );
  }

  /**
   * Withdraw a scheduled message to edit it: its text goes back to the chat's
   * draft unless it was sent meanwhile.
   */
  async withdrawScheduled(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    await this.takeOut(sessionId, this.scheduledBySession, messageId, () =>
      this.client.harness.withdrawScheduledMessage(sessionId, messageId),
    );
  }

  /** Withdraw a scheduled message for good. */
  async deleteScheduled(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    try {
      await this.client.harness.withdrawScheduledMessage(sessionId, messageId);
    } catch (error) {
      if (!isGone(error)) throw error;
    }
    this.dropQueued(sessionId, messageId);
  }

  /**
   * Send a scheduled message now. A refused delivery keeps the message with
   * its reason (published by the server) and rejects.
   */
  async sendScheduledNow(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const context = this.captureSelection();
    const updated = await this.client.harness.sendScheduledMessage(
      sessionId,
      messageId,
    );
    if (!context || !this.selectionIsCurrent(context)) return;
    this.upsertSession(updated);
    if (this.activeSessionId === sessionId)
      await this.fetchTimeline(sessionId, context, true).catch(() => undefined);
  }

  /** Rename a conversation. */
  async rename(sessionId: string, title: string): Promise<HarnessSession> {
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before renaming a session");
    try {
      const updated = await this.client.harness.rename(sessionId, title);
      if (this.workspaceIsCurrent(context)) this.upsertSession(updated);
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to rename session");
      throw error;
    }
  }

  /** Delete a conversation and its cached transcript/gates. */
  async delete(sessionId: string): Promise<void> {
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before deleting a session");
    try {
      await this.client.harness.deleteSession(sessionId);
      if (!this.workspaceIsCurrent(context)) return;
      this.sessionTombstones.add(sessionId);
      this.ownedSessionIds.delete(sessionId);
      this.trustedChildSessionIds.delete(sessionId);
      this.bumpSessionRevision(sessionId);
      this.sessions = this.sessions.filter(
        (session) => session.id !== sessionId,
      );
      this.forgetSession(sessionId);
      if (this.activeSessionId === sessionId) {
        this.activeSessionId = null;
        this.selectionGeneration += 1;
      }
      for (const childId of [...this.ownedSessionIds]) {
        if (this.sessions.some((session) => session.id === childId)) continue;
        this.ownedSessionIds.delete(childId);
      }
      this.publish();
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to delete session");
      throw error;
    }
  }

  /** Dismiss the selected session's error/abort notice for one message. */
  async dismissNotice(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<void> {
    if (!sessionId) return;
    const previous = this.setNoticeDismissed(
      sessionId,
      messageId,
      new Date().toISOString(),
    );
    if (previous !== undefined) this.publish();
    if (messageId.startsWith("local-")) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.dismissNotice(sessionId, messageId);
    } catch (error) {
      if (this.restoreNotice(sessionId, messageId, previous ?? null, context))
        this.setError(error, "Failed to dismiss notice");
      throw error;
    }
  }

  /**
   * Undo a dismissal the server refused; true when the chat it happened in
   * is still open (the failure is reported there).
   */
  private restoreNotice(
    sessionId: string,
    messageId: string,
    dismissedAt: string | null,
    context: SelectionContext | null,
  ): boolean {
    const current = context !== null && this.selectionIsCurrent(context);
    const restored =
      this.setNoticeDismissed(sessionId, messageId, dismissedAt) !== undefined;
    if (restored && current) this.publish();
    return current;
  }

  /**
   * Set when a message's notice was dismissed; returns the value before, or
   * `undefined` when the session has no such message.
   */
  private setNoticeDismissed(
    sessionId: string,
    messageId: string,
    dismissedAt: string | null,
  ): string | null | undefined {
    const messages = this.messagesBySession.get(sessionId) ?? [];
    const index = messages.findIndex((message) => message.id === messageId);
    const message = messages[index];
    if (!message) return undefined;
    const row = cloneMessage(message);
    row.notice_dismissed_at = dismissedAt;
    const next = [...messages];
    next[index] = row;
    this.messagesBySession.set(sessionId, freezeMessages(next));
    return message.notice_dismissed_at ?? null;
  }

  /** Resolve a permission request by id; its owner session is in the DTO. */
  async resolvePermission(
    requestId: string,
    response: HarnessPermissionResponse,
  ): Promise<void> {
    const request = this.permissionsById.get(requestId);
    if (!request) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.resolvePermission(
        request.session_id,
        request,
        response,
      );
      if (!this.workspaceIsCurrent(context)) return;
      this.settledGates.add(requestId);
      this.permissionsById.delete(requestId);
      this.publish();
    } catch (error) {
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to resolve permission");
      throw error;
    }
  }

  /** Submit or reject a pending question request. */
  async resolveQuestion(
    requestId: string,
    answers: string[],
    reject = false,
  ): Promise<void> {
    const request = this.questionsById.get(requestId);
    if (!request) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.resolveQuestion(request.session_id, requestId, {
        answers,
        reject,
      });
      if (!this.workspaceIsCurrent(context)) return;
      this.settledGates.add(requestId);
      this.questionsById.delete(requestId);
      this.publish();
    } catch (error) {
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to resolve question");
      throw error;
    }
  }
}
