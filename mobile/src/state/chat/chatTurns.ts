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
      freezeTree(
        createOptimisticPrompt({
          sessionId: "",
          content: prompt,
          skillIds: options.skillIds,
          harnessId: options.harnessId,
        }),
      );
    this.pendingPrompt = { workspaceId, message: optimistic };
    this.pendingSends.add(`new:${workspaceId}`);
    this.publish();
    try {
      const session = await this.client.harness.createSession(workspaceId, {
        prompt,
        mode: options.mode,
        agent_name: options.mode,
        model: options.model ?? "",
        reasoning_effort: options.reasoningEffort ?? "",
        skill_ids: options.skillIds ?? [],
        harness_id: options.harnessId,
      });
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        this.workspaceGeneration !== workspaceGeneration
      ) {
        return session;
      }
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
      const context = this.captureSelection()!;
      try {
        await Promise.all(
          collectDescendantSessionIds(session.id, this.sessions).map((id) =>
            this.fetchTimeline(id, context),
          ),
        );
      } catch (error) {
        if (this.selectionIsCurrent(context)) {
          this.setError(
            error,
            "Chat was created but its transcript could not be refreshed",
          );
        }
      }
      return session;
    } catch (error) {
      if (!this.disposed && this.workspaceGeneration === workspaceGeneration) {
        this.setError(error, "Failed to create chat");
      }
      throw error;
    } finally {
      this.clearPendingPrompt(optimistic.id);
      this.pendingSends.delete(`new:${workspaceId}`);
      this.publish();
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
    const message = freezeTree(
      createOptimisticPrompt({
        sessionId: sessionId ?? "",
        content: text,
        skillIds: options.skillIds,
        harnessId: session?.harness_id ?? options.harnessId,
      }),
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
      !preview ||
      preview.sessionId !== sessionId ||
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
    const workspaceGeneration = this.workspaceGeneration;
    const workspaceId = this.workspaceId;
    if (!workspaceId)
      return Promise.reject(
        new Error("Open a workspace before sending a message"),
      );
    const flight = this.performSend(
      sessionId,
      workspaceId,
      workspaceGeneration,
      prompt,
      options,
    ).finally(() => {
      if (this.sendFlights.get(sessionId) === flight)
        this.sendFlights.delete(sessionId);
    });
    this.sendFlights.set(sessionId, flight);
    return flight;
  }

  private async performSend(
    sessionId: string,
    workspaceId: string,
    workspaceGeneration: number,
    prompt: string,
    options: ChatRunOptions,
  ): Promise<HarnessSession> {
    const session = this.sessions.find((row) => row.id === sessionId);
    if (!session) throw new Error("The active session no longer exists");
    assertHarnessSessionSelection(session, options);
    // The prompt shows at once. The send endpoint persists it before
    // returning; the snapshot fetched then hands the row over to the server's
    // copy (never to an identical older prompt).
    const previewed = this.takePreview(sessionId, prompt);
    const optimistic =
      previewed ??
      freezeTree(
        createOptimisticPrompt({
          sessionId,
          content: prompt,
          skillIds: options.skillIds,
          harnessId: session.harness_id,
        }),
      );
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
    this.pendingSends.add(sessionId);
    this.publish();
    try {
      const updated = await this.client.harness.send(sessionId, {
        prompt,
        mode: options.mode,
        model: options.model,
        reasoning_effort: options.reasoningEffort,
        skill_ids: options.skillIds,
      });
      if (
        this.disposed ||
        this.workspaceId !== workspaceId ||
        this.workspaceGeneration !== workspaceGeneration
      ) {
        return updated;
      }
      this.upsertSession(updated);
      const reconcile = this.captureSelection();
      if (reconcile && this.activeSessionId === sessionId) {
        try {
          await this.fetchTimeline(sessionId, reconcile);
        } catch (error) {
          if (this.selectionIsCurrent(reconcile)) {
            this.setError(error, "Message sent but transcript refresh failed");
          }
        }
      }
      return updated;
    } catch (error) {
      if (!this.disposed && this.workspaceGeneration === workspaceGeneration) {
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

  /** Stop the selected session's current run. */
  async abort(
    sessionId = this.activeSessionId,
  ): Promise<HarnessSession | null> {
    if (!sessionId) return null;
    const context = this.captureSelection();
    if (!context) return null;
    try {
      const updated = await this.client.harness.abort(sessionId);
      if (
        this.workspaceGeneration !== context.workspaceGeneration ||
        this.disposed
      )
        return updated;
      this.upsertSession(updated);
      if (updated.status === "idle" && this.isInActiveLineage(sessionId)) {
        await this.fetchTimeline(sessionId, this.captureSelection()!, true);
      }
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
      const request = this.timeline.edit(
        sessionId,
        messageId,
        { content: prompt, skillIds: options.skillIds },
        () =>
          this.client.harness.edit(sessionId, messageId, {
            prompt,
            mode: options.mode ?? "",
            model: options.model ?? "",
            reasoning_effort: options.reasoningEffort ?? "",
            skill_ids: options.skillIds ?? [],
          }),
      );
      this.publish();
      const updated = await request;
      if (this.selectionIsCurrent(context)) {
        this.upsertSession(updated);
        await this.fetchTimeline(sessionId, context).catch((error) => {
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
      if (
        this.disposed ||
        this.workspaceGeneration !== context.workspaceGeneration ||
        this.workspaceId !== context.workspaceId
      ) {
        return forked;
      }
      this.upsertSession(forked);
      this.selectSession(forked.id);
      const nextContext = this.captureSelection()!;
      try {
        await Promise.all(
          collectDescendantSessionIds(forked.id, this.sessions).map((id) =>
            this.fetchTimeline(id, nextContext),
          ),
        );
      } catch (error) {
        if (this.selectionIsCurrent(nextContext))
          this.setError(
            error,
            "Conversation was forked but could not be loaded",
          );
      }
      return forked;
    } catch (error) {
      if (this.selectionIsCurrent(context))
        this.setError(error, "Failed to fork conversation");
      throw error;
    }
  }
}
