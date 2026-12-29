/** Starting, editing and forking runs, with optimistic prompts. */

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
  isStoredPrompt,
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
import type { Delivery } from "../messageOutbox";

/** A message for an open chat, with the workspace it was sent in. */
interface SendRequest {
  sessionId: string;
  workspaceId: string;
  workspaceGeneration: number;
  prompt: string;
  options: ChatRunOptions;
}

/** A new chat with its first message. */
interface CreateRequest {
  workspaceId: string;
  workspaceGeneration: number;
  prompt: string;
  options: ChatRunOptions & {
    mode: HarnessSessionMode;
    harnessId: HarnessId;
  };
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
    const flight = this.performCreate({
      workspaceId,
      workspaceGeneration,
      prompt,
      options: { ...options, mode, harnessId },
    }).finally(() => {
      if (this.createFlights.get(workspaceId) === flight)
        this.createFlights.delete(workspaceId);
    });
    this.createFlights.set(workspaceId, flight);
    return flight;
  }

  private async performCreate(request: CreateRequest): Promise<HarnessSession> {
    const { workspaceId, workspaceGeneration, prompt, options } = request;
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
        this.requestCreate(request),
      );
      if (this.workspaceIsCurrent({ workspaceGeneration }))
        await this.adoptCreatedSession(
          session,
          optimistic,
          this.activeSessionId === null && (options.mayOpen?.() ?? true),
        );
      return session;
    } finally {
      this.clearPendingPrompt(optimistic.id);
      this.pendingSends.delete(`new:${workspaceId}`);
      this.publish();
    }
  }

  private requestCreate({
    workspaceId,
    prompt,
    options,
  }: CreateRequest): Promise<HarnessSession> {
    const message = {
      kind: "create" as const,
      workspaceId,
      input: {
        prompt,
        mode: options.mode,
        agent_name: options.mode,
        model: options.model ?? "",
        reasoning_effort: options.reasoningEffort ?? "",
        skill_ids: options.skillIds ?? [],
        harness_id: options.harnessId,
      },
    };
    return this.outbox.deliver(
      this.messageServer,
      message,
      (delivery) => delivery.turn(message),
      options.onNoted,
    );
  }

  /** The request of a message that starts a run, announced to the platform. */
  private sendRun<T>(run: SentChatRun, request: Promise<T>): Promise<T> {
    this.options.onRunSent?.(run, request);
    return request;
  }

  /**
   * List the created chat with the prompt row the composer showed, and `open`
   * it unless the user is in another chat by now.
   */
  private async adoptCreatedSession(
    session: HarnessSession,
    optimistic: HarnessMessage,
    open: boolean,
  ): Promise<void> {
    this.upsertSession(session);
    if (open) this.selectSession(session.id);
    // The same row moves into the chat; its echo inherits the render key. A
    // repeated request may answer with a chat that is known already.
    if (!this.messagesBySession.has(session.id))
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
    if (!open) return;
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

  private performSend(request: SendRequest): Promise<HarnessSession> {
    const { sessionId, prompt, options } = request;
    const message = {
      kind: "send" as const,
      sessionId,
      input: harnessMessageIn(prompt, options),
    };
    return this.sendTurn(request, () =>
      this.outbox.deliver(
        this.messageServer,
        message,
        (delivery) => this.deliverTurn(request, delivery),
        options.onNoted,
      ),
    );
  }

  /** The open chat is busy with `send`, which starts its next run. */
  protected async sendTurn(
    { sessionId, workspaceId, options }: SendRequest,
    send: () => Promise<HarnessSession>,
  ): Promise<HarnessSession> {
    const session = this.sessions.find((row) => row.id === sessionId);
    if (!session) throw new Error("The active session no longer exists");
    assertHarnessSessionSelection(session, options);
    this.pendingSends.add(sessionId);
    this.publish();
    try {
      return await this.sendRun(
        { sessionId, workspaceId, title: this.sessionTitle(sessionId) },
        send(),
      );
    } finally {
      this.pendingSends.delete(sessionId);
      if (!this.disposed) this.publish();
    }
  }

  /** Give the server a noted message for an open chat and show it there. */
  protected async deliverTurn(
    request: SendRequest,
    delivery: Delivery,
  ): Promise<HarnessSession> {
    const { sessionId, workspaceGeneration, prompt, options } = request;
    const optimistic = this.showSentPrompt(request, delivery.mayBeKnown);
    this.publish();
    let updated: HarnessSession | null;
    try {
      updated = await delivery.turn({
        kind: "send",
        sessionId,
        input: harnessMessageIn(prompt, options),
      });
    } catch (error) {
      const stored = this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES;
      // The answer got lost, but the server's copy is here already.
      updated = isStoredPrompt(stored, optimistic.id)
        ? (this.sessions.find((row) => row.id === sessionId) ?? null)
        : null;
      if (!updated) {
        // The composer gets the text back; the bubble must not stay.
        if (this.workspaceIsCurrent({ workspaceGeneration }))
          this.dropOptimisticPrompt(sessionId, optimistic.id);
        throw error;
      }
    }
    if (this.workspaceIsCurrent({ workspaceGeneration })) {
      this.upsertSession(updated);
      await this.reconcileSent(sessionId);
    }
    return updated;
  }

  private sessionTitle(sessionId: string): string {
    return this.sessions.find((row) => row.id === sessionId)?.title ?? "";
  }

  /**
   * The prompt shows at once. The send endpoint persists it before
   * returning; the snapshot fetched then hands the row over to the server's
   * copy (never to an identical older prompt). After a try without an answer
   * (`mayBeKnown`) the transcript may show that copy already.
   */
  private showSentPrompt(
    request: SendRequest,
    mayBeKnown: boolean,
  ): HarnessMessage {
    const { sessionId, prompt, options } = request;
    const session = this.sessions.find((row) => row.id === sessionId);
    const previewed = this.takePreview(sessionId, prompt);
    const optimistic =
      previewed ??
      optimisticPrompt(
        sessionId,
        prompt,
        options.skillIds,
        session?.harness_id,
      );
    const shown = this.messagesBySession.get(sessionId) ?? EMPTY_MESSAGES;
    const known = shown.some(
      (row) => row.role === "user" && row.content === optimistic.content,
    );
    if (!previewed && mayBeKnown && known) return optimistic;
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
  protected async reconcileSent(sessionId: string): Promise<void> {
    const reconcile = this.captureSelection();
    if (!reconcile || this.activeSessionId !== sessionId) return;
    try {
      await this.fetchTimeline(sessionId, reconcile);
    } catch (error) {
      if (this.selectionIsCurrent(reconcile))
        this.setError(error, "Message sent but transcript refresh failed");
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
    const message = {
      kind: "edit" as const,
      sessionId,
      messageId,
      input: harnessMessageIn(prompt, options),
    };
    return this.timeline.edit(
      sessionId,
      messageId,
      {
        content: prompt,
        ...(options.skillIds ? { skillIds: options.skillIds } : {}),
      },
      () =>
        this.outbox.deliver(
          this.messageServer,
          message,
          (delivery) => delivery.turn(message),
          options.onNoted,
        ),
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
      // The user is in another chat by now; the copy waits in the list.
      if (!this.selectionIsCurrent(context)) return forked;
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
