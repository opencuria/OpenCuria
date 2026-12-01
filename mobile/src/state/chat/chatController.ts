/**
 * Framework-neutral owner for one mobile harness chat view. It is built in
 * layers, each extending the one before: `chatStore` (state, snapshot,
 * selection guards), `chatSync` (opening, refreshing, read markers),
 * `chatEvents` (realtime), `chatTurns` (runs) and this file (queued and
 * scheduled messages, gates, notices, renaming and deleting).
 */

import { ApiRequestError } from "@opencuria/client/api";
import type {
  HarnessPermissionResponse,
  HarnessScheduledMessage,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import { hasDeliveredSteer } from "@opencuria/chat-core/harnessReducer";
import { assertHarnessSessionSelection } from "@opencuria/chat-core/harnessModels";
import { cloneMessage } from "@opencuria/chat-core/harnessSnapshots";
import { freezeMessages, type ChatRunOptions } from "./chatSnapshot";
import { ChatTurns } from "./chatTurns";

/** The withdrawn item, or `null` when the server no longer has it. */
async function withdrawn<T>(request: Promise<T>): Promise<T | null> {
  try {
    return await request;
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 404) return null;
    throw error;
  }
}

/**
 * Stateful harness controller bound to an authenticated shared client.
 * The parent owns workspace navigation, auth, and native foreground events.
 */
export class ChatController extends ChatTurns {
  /**
   * Stop the running turn. The server drops queued steers on stop; their
   * texts (unless delivered meanwhile) are returned for the composer.
   */
  async stop(sessionId = this.activeSessionId): Promise<string[]> {
    if (!sessionId) return [];
    const queued = [...(this.steersBySession.get(sessionId) ?? [])];
    const updated = await this.abort(sessionId);
    if (!updated || this.disposed) return [];
    if (this.steersBySession.has(sessionId)) this.setSteers(sessionId, []);
    const messages = this.messagesBySession.get(sessionId) ?? [];
    return queued
      .filter((steer) => !hasDeliveredSteer(messages, steer.id))
      .map((steer) => steer.content);
  }

  /**
   * Send a message into the running turn ("steering"). The server queues it
   * for the turn's next step; when the run already ended it is sent as a
   * regular turn with `options` instead.
   */
  async steer(prompt: string, options: ChatRunOptions = {}): Promise<void> {
    this.assertLive();
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const sessionId = this.activeSessionId;
    const context = this.captureSelection();
    if (!sessionId || !context)
      throw new Error("Open a running chat before steering it");
    const revision = this.steerRevisions.get(sessionId) ?? 0;
    try {
      const steer = await this.client.harness.steer(sessionId, prompt);
      const queue = this.steersBySession.get(sessionId) ?? [];
      // The socket snapshot normally lands first; only fill the gap.
      if (
        this.selectionIsCurrent(context) &&
        revision === (this.steerRevisions.get(sessionId) ?? 0) &&
        !queue.some((item) => item.id === steer.id) &&
        !hasDeliveredSteer(
          this.messagesBySession.get(sessionId) ?? [],
          steer.id,
        )
      )
        this.setSteers(sessionId, [...queue, steer]);
    } catch (error) {
      if (
        error instanceof ApiRequestError &&
        error.status === 409 &&
        error.code === "no_active_run"
      ) {
        await this.send(prompt, options);
        return;
      }
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to send message");
      throw error;
    }
  }

  /** Withdraw a queued steer; its text, or `null` once it was delivered. */
  async withdrawSteer(
    steerId: string,
    sessionId = this.activeSessionId,
  ): Promise<string | null> {
    if (!sessionId) return null;
    const steer = await withdrawn(
      this.client.harness.withdraw(sessionId, steerId),
    );
    const queue = this.steersBySession.get(sessionId) ?? [];
    if (queue.some((item) => item.id === steerId))
      this.setSteers(
        sessionId,
        queue.filter((item) => item.id !== steerId),
      );
    return steer?.content ?? null;
  }

  /** Schedule a message for the open chat; it is sent at `sendAt`. */
  async schedule(
    prompt: string,
    sendAt: Date,
    options: ChatRunOptions = {},
  ): Promise<HarnessScheduledMessage> {
    this.assertLive();
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const sessionId = this.activeSessionId;
    const context = this.captureSelection();
    if (!sessionId || !context)
      throw new Error("Open a chat before scheduling a message");
    const session = this.sessions.find((row) => row.id === sessionId);
    if (session) assertHarnessSessionSelection(session, options);
    const revision = this.scheduledRevisions.get(sessionId) ?? 0;
    const message = await this.client.harness.scheduleMessage(sessionId, {
      prompt,
      send_at: sendAt.toISOString(),
      mode: options.mode,
      model: options.model,
      reasoning_effort: options.reasoningEffort,
      skill_ids: options.skillIds,
    });
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (
      this.selectionIsCurrent(context) &&
      revision === (this.scheduledRevisions.get(sessionId) ?? 0) &&
      !scheduled.some((item) => item.id === message.id)
    )
      this.setScheduled(sessionId, [...scheduled, message]);
    return message;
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

  /** Withdraw a scheduled message, e.g. to edit it; `null` once it is gone. */
  async withdrawScheduled(
    messageId: string,
    sessionId = this.activeSessionId,
  ): Promise<HarnessScheduledMessage | null> {
    if (!sessionId) return null;
    const message = await withdrawn(
      this.client.harness.withdrawScheduledMessage(sessionId, messageId),
    );
    const scheduled = this.scheduledBySession.get(sessionId) ?? [];
    if (scheduled.some((item) => item.id === messageId))
      this.setScheduled(
        sessionId,
        scheduled.filter((item) => item.id !== messageId),
      );
    return message;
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
      if (
        this.workspaceGeneration === context.workspaceGeneration &&
        !this.disposed
      )
        this.upsertSession(updated);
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
      if (
        this.disposed ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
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
    const messages = this.messagesBySession.get(sessionId);
    const messageIndex =
      messages?.findIndex((message) => message.id === messageId) ?? -1;
    const previous =
      messageIndex >= 0
        ? messages?.[messageIndex]?.notice_dismissed_at
        : undefined;
    if (messageIndex >= 0 && messages) {
      const next = [...messages];
      const row = cloneMessage(messages[messageIndex]!);
      row.notice_dismissed_at = new Date().toISOString();
      next[messageIndex] = row;
      this.messagesBySession.set(sessionId, freezeMessages(next));
      this.publish();
    }
    if (messageId.startsWith("local-")) return;
    const context = this.captureSelection();
    try {
      await this.client.harness.dismissNotice(sessionId, messageId);
    } catch (error) {
      const currentMessages = this.messagesBySession.get(sessionId);
      const index =
        currentMessages?.findIndex((message) => message.id === messageId) ?? -1;
      if (index >= 0 && currentMessages) {
        const next = [...currentMessages];
        const row = cloneMessage(currentMessages[index]!);
        row.notice_dismissed_at = previous ?? null;
        next[index] = row;
        this.messagesBySession.set(sessionId, freezeMessages(next));
        if (context && this.selectionIsCurrent(context)) this.publish();
      }
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to dismiss notice");
      throw error;
    }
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
      if (
        this.disposed ||
        !context ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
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
      await this.client.harness.resolveQuestion(
        request.session_id,
        requestId,
        answers,
        reject,
      );
      if (
        this.disposed ||
        !context ||
        this.workspaceGeneration !== context.workspaceGeneration
      )
        return;
      this.questionsById.delete(requestId);
      this.publish();
    } catch (error) {
      if (context && this.selectionIsCurrent(context))
        this.setError(error, "Failed to resolve question");
      throw error;
    }
  }
}
