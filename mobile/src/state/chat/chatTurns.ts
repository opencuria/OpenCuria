/** Starting, editing, forking and stopping runs, with optimistic prompts. */

import type {
  HarnessId,
  HarnessMessage,
  HarnessSession,
  HarnessSessionMode,
} from "@opencuria/chat-core/harness";
import { collectDescendantSessionIds } from "@opencuria/chat-core/harnessSubtaskActivity";
import { assertHarnessSessionSelection } from "@opencuria/chat-core/harnessModels";
import {
  createOptimisticPrompt,
  withoutOptimisticPrompt,
} from "@opencuria/chat-core/optimisticPrompts";
import {
  EMPTY_MESSAGES,
  freezeMessages,
  freezeTree,
  type ChatRunOptions,
} from "./chatSnapshot";
import { ChatEvents } from "./chatEvents";
import type { SentChatRun } from "./chatStore";
import { harnessMessageIn } from "@opencuria/chat-core/harness";

/** A message for an open chat, with the workspace it was sent in. */
interface SendRequest {
  sessionId: string;
  workspaceId: string;
  workspaceGeneration: number;
  prompt: string;
  options: ChatRunOptions;
}

/** A prompt row shown before the server has it. */
function optimisticPrompt(
  sessionId: string,
  content: string,
  skillIds: string[] | undefined,
  harnessId: HarnessId | undefined,
): HarnessMessage {
  return freezeTree(
    createOptimisticPrompt({ sessionId, content, skillIds, harnessId }),
  );
}

/** Turn actions of `ChatController`; see `chatController.ts`. */
export abstract class ChatTurns extends ChatEvents {
  /** Create a new server conversation and seed its user row after POST success. */
  create(
    prompt: string,
    options: ChatRunOptions = {},
  ): Promise<HarnessSession> {
    this.assertLive();
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      return Promise.reject(
        new Error("Open a workspace before creating a chat"),
      );
    if (!prompt.trim())
      return Promise.reject(new Error("Prompt cannot be empty"));
    const existing = this.createFlights.get(workspaceId);
    if (existing) return existing;
    const workspaceGeneration = this.workspaceGeneration;
    const mode = options.mode ?? "build";
    const harnessId = options.harnessId ?? "native";
    const flight = this.performCreate(
      workspaceId,
      workspaceGeneration,
      prompt,
      {
        ...options,
        mode,
        harnessId,
      },
    ).finally(() => {
      if (this.createFlights.get(workspaceId) === flight)
        this.createFlights.delete(workspaceId);
    });
    this.createFlights.set(workspaceId, flight);
    return flight;
  }

  private async performCreate(
    workspaceId: string,
    workspaceGeneration: number,
    prompt: string,
    options: ChatRunOptions & {
      mode: HarnessSessionMode;
      harnessId: HarnessId;
    },
  ): Promise<HarnessSession> {
    // The new chat shows its prompt while the server creates it.
    const optimistic =
      this.takePreview(null, prompt) ??
      optimisticPrompt("", prompt, options.skillIds, options.harnessId);
    this.pendingPrompt = { workspaceId, message: optimistic };
    this.pendingSends.add(`new:${workspaceId}`);
    this.publish();
    try {
      const session = await this.sendRun(
        { sessionId: null, workspaceId, title: prompt },
        this.client.harness.createSession(workspaceId, {
          prompt,
          mode: options.mode,
          agent_name: options.mode,
          model: options.model ?? "",
          reasoning_effort: options.reasoningEffort ?? "",
          skill_ids: options.skillIds ?? [],
          harness_id: options.harnessId,
        }),
      );
      if (this.workspaceIsCurrent({ workspaceGeneration }))
        await this.adoptCreatedSession(session, optimistic);
      return session;
    } catch (error) {
      if (this.workspaceIsCurrent({ workspaceGeneration }))
        this.setError(error, "Failed to create chat");
      throw error;
    } finally {
      this.clearPendingPrompt(optimistic.id);
      this.pendingSends.delete(`new:${workspaceId}`);
      this.publish();
    }
  }

  /** The request of a message that starts a run, announced to the platform. */
  private sendRun<T>(run: SentChatRun, request: Promise<T>): Promise<T> {
    this.options.onRunSent?.(run, request);
    return request;
  }

  /** Open the created chat with the prompt row the composer showed. */
  private async adoptCreatedSession(
    session: HarnessSession,
    optimistic: HarnessMessage,
  ): Promise<void> {
    this.upsertSession(session);
    this.selectSession(session.id);
    // The same row moves into the chat; its echo inherits the render key.
    this.messagesBySession.set(
      session.id,
      freezeMessages([
        {
          ...optimistic,
          session_id: session.id,
          harness_id: session.harness_id,
        },
      ]),
    );
    this.clearPendingPrompt(optimistic.id);
    this.touchTranscript(session.id, true);
    this.publish();
    await this.loadLineage(
      session.id,
      "Chat was created but its transcript could not be refreshed",
    );
  }

  /** Load a chat and its subtasks; a failure is reported in the open chat. */
  private async loadLineage(sessionId: string, failure: string): Promise<void> {
    const context = this.requireSelection();
    try {
      await Promise.all(
        collectDescendantSessionIds(sessionId, this.sessions).map((id) =>
          this.fetchTimeline(id, context),
        ),
      );
    } catch (error) {
      if (this.selectionIsCurrent(context)) this.setError(error, failure);
    }
  }

  /**
   * Show a prompt before it can be sent, e.g. while its attachments upload.
   * `send` takes the row over with the final text; the returned function takes
   * it back when sending is given up, and does nothing once it was sent.
   */
  previewPrompt(text: string, options: ChatRunOptions = {}): () => void {
    this.assertLive();
    const workspaceId = this.workspaceId;
    if (!workspaceId || !text.trim()) return () => undefined;
    const sessionId = this.activeSessionId;
    const session = this.sessions.find((row) => row.id === sessionId);
    const message = optimisticPrompt(
      sessionId ?? "",
      text,
      options.skillIds,
      session?.harness_id ?? options.harnessId,
    );
    if (sessionId) {
      this.messagesBySession.set(
        sessionId,
        freezeMessages([
          ...(this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES),
          message,
        ]),
      );
      this.touchTranscript(sessionId);
    } else {
      this.pendingPrompt = { workspaceId, message };
    }
    this.preview = {
      workspaceGeneration: this.workspaceGeneration,
      sessionId,
      message,
    };
    this.publish();
    return () => {
      if (this.disposed || this.preview?.message.id !== message.id) return;
      this.preview = null;
      if (sessionId) this.dropOptimisticPrompt(sessionId, message.id);
      else this.clearPendingPrompt(message.id);
      this.publish();
    };
  }

  /** The previewed row for this send, now with its final text. */
  private takePreview(
    sessionId: string | null,
    prompt: string,
  ): HarnessMessage | null {
    const preview = this.preview;
    if (
      preview?.sessionId !== sessionId ||
      preview.workspaceGeneration !== this.workspaceGeneration
    )
      return null;
    this.preview = null;
    return freezeTree({ ...preview.message, content: prompt.trim() });
  }

  private clearPendingPrompt(promptId: string): void {
    if (this.pendingPrompt?.message.id === promptId) this.pendingPrompt = null;
  }

  /** A prompt the server rejected leaves the transcript. */
  private dropOptimisticPrompt(sessionId: string, promptId: string): void {
    const current = this.messagesBySession.get(sessionId);
    if (!current) return;
    const next = withoutOptimisticPrompt(current, promptId);
    if (next !== current)
      this.messagesBySession.set(sessionId, freezeMessages(next));
  }

  /** Send to the selected session, creating one when the composer is in new-chat mode. */
  send(prompt: string, options: ChatRunOptions = {}): Promise<HarnessSession> {
    this.assertLive();
    if (!prompt.trim())
      return Promise.reject(new Error("Prompt cannot be empty"));
    const sessionId = this.activeSessionId;
    if (!sessionId) return this.create(prompt, options);
    const existing = this.sendFlights.get(sessionId);
    if (existing) return existing;
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      return Promise.reject(
        new Error("Open a workspace before sending a message"),
      );
    const flight = this.performSend({
      sessionId,
      workspaceId,
      workspaceGeneration: this.workspaceGeneration,
      prompt,
      options,
    }).finally(() => {
      if (this.sendFlights.get(sessionId) === flight)
        this.sendFlights.delete(sessionId);
    });
    this.sendFlights.set(sessionId, flight);
    return flight;
  }

  private async performSend(request: SendRequest): Promise<HarnessSession> {
    const { sessionId, workspaceId, workspaceGeneration, prompt, options } =
      request;
    const optimistic = this.showSentPrompt(request);
    this.pendingSends.add(sessionId);
    this.publish();
    try {
      const updated = await this.sendRun(
        { sessionId, workspaceId, title: this.sessionTitle(sessionId) },
        this.client.harness.send(sessionId, harnessMessageIn(prompt, options)),
      );
      if (this.workspaceIsCurrent({ workspaceGeneration })) {
        this.upsertSession(updated);
        await this.reconcileSent(sessionId);
      }
      return updated;
    } catch (error) {
      if (this.workspaceIsCurrent({ workspaceGeneration })) {
        // The composer gets the text back; the bubble must not stay.
        this.dropOptimisticPrompt(sessionId, optimistic.id);
        this.setError(error, "Failed to send message");
      }
      throw error;
    } finally {
      this.pendingSends.delete(sessionId);
      if (!this.disposed) this.publish();
    }
  }

  private sessionTitle(sessionId: string): string {
    return this.sessions.find((row) => row.id === sessionId)?.title ?? "";
  }

  /**
   * The prompt shows at once. The send endpoint persists it before
   * returning; the snapshot fetched then hands the row over to the server's
   * copy (never to an identical older prompt).
   */
  private showSentPrompt(request: SendRequest): HarnessMessage {
    const { sessionId, prompt, options } = request;
    const session = this.sessions.find((row) => row.id === sessionId);
    if (!session) throw new Error("The active session no longer exists");
    assertHarnessSessionSelection(session, options);
    const previewed = this.takePreview(sessionId, prompt);
    const optimistic =
      previewed ??
      optimisticPrompt(sessionId, prompt, options.skillIds, session.harness_id);
    const shown = this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES;
    this.messagesBySession.set(
      sessionId,
      freezeMessages(
        previewed
          ? shown.map((row) => (row.id === previewed.id ? previewed : row))
          : [...shown, optimistic],
      ),
    );
    this.touchTranscript(sessionId);
    return optimistic;
  }

  /** Load the open chat after a send; a failure keeps the sent message. */
  private async reconcileSent(sessionId: string): Promise<void> {
    const reconcile = this.captureSelection();
    if (!reconcile || this.activeSessionId !== sessionId) return;
    try {
      await this.fetchTimeline(sessionId, reconcile);
    } catch (error) {
      if (this.selectionIsCurrent(reconcile))
        this.setError(error, "Message sent but transcript refresh failed");
    }
  }

  /** Stop the selected session's current run. */
  async abort(
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession | null> {
    if (!sessionId) return null;
    const context = this.captureSelection();
    if (!context) return null;
    try {
      const updated = await this.client.harness.abort(sessionId);
      if (!this.workspaceIsCurrent(context)) return updated;
      this.upsertSession(updated);
      if (updated.status === "idle" && this.isInActiveLineage(sessionId))
        await this.fetchTimeline(sessionId, this.requireSelection(), true);
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to stop the run");
      throw error;
    }
  }

  /**
   * Rerun from an edited prompt. The new text shows at once in the prompt's
   * bubble and the replaced turns leave (the shared timeline owns both); a
   * rejected edit restores them.
   */
  async edit(
    messageId: string,
    prompt: string,
    options: ChatRunOptions = {},
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession> {
    if (!sessionId) throw new Error("There is no active session to edit");
    if (!prompt.trim()) throw new Error("Prompt cannot be empty");
    const context = this.captureSelection();
    if (!context) throw new Error("Open a workspace before editing a message");
    const session = this.sessions.find((row) => row.id === sessionId);
    if (session) assertHarnessSessionSelection(session, options);
    // Like a send: the composer shows a turn on its way, and the run it
    // starts is not an unknown one to load.
    this.pendingSends.add(sessionId);
    try {
      const request = this.sendRun(
        {
          sessionId,
          workspaceId: context.workspaceId,
          title: this.sessionTitle(sessionId),
        },
        this.requestEdit(sessionId, messageId, prompt, options),
      );
      this.publish();
      const updated = await request;
      if (this.selectionIsCurrent(context)) {
        this.upsertSession(updated);
        await this.fetchTimeline(sessionId, context).catch((error: unknown) => {
          this.setError(
            error,
            "Message was edited but transcript refresh failed",
          );
        });
      }
      return updated;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to edit message");
      throw error;
    } finally {
      this.pendingSends.delete(sessionId);
      this.publish();
    }
  }

  /** Show the edited prompt at once and send the edit (the timeline owns both). */
  private requestEdit(
    sessionId: string,
    messageId: string,
    prompt: string,
    options: ChatRunOptions,
  ): Promise<HarnessSession> {
    return this.timeline.edit(
      sessionId,
      messageId,
      {
        content: prompt,
        ...(options.skillIds ? { skillIds: options.skillIds } : {}),
      },
      () =>
        this.client.harness.edit(sessionId, messageId, {
          prompt,
          mode: options.mode ?? "",
          model: options.model ?? "",
          reasoning_effort: options.reasoningEffort ?? "",
          skill_ids: options.skillIds ?? [],
        }),
    );
  }

  /** Copy through an assistant answer, or the full session, without starting a run. */
  async fork(
    afterMessageId?: string,
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession | null> {
    if (!sessionId) return null;
    const context = this.captureSelection();
    if (!context) return null;
    try {
      const forked = await this.client.harness.fork(
        sessionId,
        afterMessageId ? { message_id: afterMessageId } : {},
      );
      if (!this.workspaceIsCurrent(context)) return forked;
      this.upsertSession(forked);
      this.selectSession(forked.id);
      await this.loadLineage(
        forked.id,
        "Conversation was forked but could not be loaded",
      );
      return forked;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to fork conversation");
      throw error;
    }
  }
}
