import { useCallback, useRef, useState, useSyncExternalStore } from "react";

import { runNotice } from "@opencuria/chat-core/composerSheets";
import type {
  HarnessMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import {
  filterMentionCandidates,
  mentionFileSearchQuery,
} from "@opencuria/chat-core/harnessMentions";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import { joinDraft } from "@opencuria/chat-core/restoredDraft";
import { editOf, newChatOf } from "@opencuria/chat-core/unsentMessages";
import { isNoActiveRun } from "@opencuria/client/api";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ComposerSubmission } from "../components/composer/ChatComposer.types";
import type {
  ComposerNotice,
  ComposerQueue,
} from "../components/composer/ComposerSheets.types";
import type { ComposerAttachment } from "../platform/pickers";
import type { ChatController } from "../state/chat/chatController";
import type {
  ChatControllerSnapshot,
  ChatShell,
  ChatSource,
} from "../state/chat/chatSnapshot";
import { useChatPart } from "../state/chat/useChatPart";
import { deliveryError, errorMessage } from "@opencuria/client/failures";
import { MessageWaits } from "../state/messageOutbox";
import { sameFields } from "../state/same";
import { showToast } from "../ui/toast";
import { useLatest } from "../ui/useLatest";
import type { ChatNavigator } from "./chatNavigator";
import {
  finishPromptEdit,
  scheduleSubmission,
  sendSubmission,
  submitPromptEdit,
  type ComposerContext,
  type EditTarget,
} from "./composerSubmit";

/** A sent prompt edited in the composer; the chat's own draft waits meanwhile. */
interface PromptEdit {
  messageId: string;
  /** The prompt's bubble; sending the edit shows the new text in it. */
  bubbleKey: string;
  sessionId: string;
  text: string;
  attachments: ComposerAttachment[];
  /** Sent and waiting for the server; a failure gives the text back. */
  sending?: boolean;
}

type TextUpdate = string | ((current: string) => string);

/** The requests of submitting plus the file search for mentions. */
type ComposerInputClient = Omit<
  NonNullable<ComposerContext["client"]>,
  "files"
> & {
  files: NonNullable<ComposerContext["client"]>["files"] &
    Pick<OpenCuriaClient["files"], "findFiles">;
};

/** Submitting plus the queue of outgoing messages and the run notice. */
type ComposerInputController = NonNullable<ComposerContext["controller"]> &
  Pick<
    ChatController,
    | "withdrawSteer"
    | "sendScheduledNow"
    | "reschedule"
    | "withdrawScheduled"
    | "deleteScheduled"
    | "dismissNotice"
  >;

/** What the composer works with besides the submission context. */
export interface ComposerInput extends Omit<
  ComposerContext,
  "activeSessionId" | "client" | "controller"
> {
  client: ComposerInputClient | null;
  controller: ComposerInputController | null;
  chat: ChatShell;
  /** The chat with its messages. */
  transcript: ChatSource;
  offline: boolean;
}

/**
 * The edit on screen ends with its chat, offline, or once its bubble is gone,
 * e.g. edited elsewhere; sent from here, it keeps the bubble.
 */
function useShownEdit(
  editing: PromptEdit | null,
  { chat, transcript, offline, navigationReady }: ComposerInput,
): PromptEdit | null {
  const bubbleKey = editing?.bubbleKey;
  const hasBubble = useCallback(
    ({ messages }: ChatControllerSnapshot) =>
      bubbleKey !== undefined &&
      messages.some((message) => messageRenderKey(message) === bubbleKey),
    [bubbleKey],
  );
  const bubbleShown = useChatPart(transcript, hasBubble);
  if (!editing || offline || editing.sessionId !== chat.activeSessionId)
    return null;
  return bubbleShown || !navigationReady ? editing : null;
}

/** Editing a sent prompt in the composer instead of the chat's draft. */
function usePromptEdit(input: ComposerInput) {
  const [editing, setEditing] = useState<PromptEdit | null>(null);
  const activeEdit = useShownEdit(editing, input);
  if (editing && !activeEdit) setEditing(null);
  /** Text typed into the composer: the edit on screen or the chat's draft. */
  const setComposerText = (update: TextUpdate) => {
    if (!activeEdit) {
      input.setDraft(update);
      return;
    }
    setEditing(
      (current) =>
        current && {
          ...current,
          text: typeof update === "function" ? update(current.text) : update,
        },
    );
  };
  const setComposerAttachments = (files: ComposerAttachment[]) => {
    if (!activeEdit) {
      input.setAttachments(files);
      return;
    }
    setEditing((current) => current && { ...current, attachments: files });
  };
  /** The text of an edit that did not reach the server; its skills go along. */
  const takeBack = ({ sessionId, messageId }: EditTarget): string => {
    const { text, skillIds } = input.outbox.takeBack(
      editOf(sessionId, messageId),
    );
    if (skillIds.length > 0)
      input.setSkillIds((current) => [...new Set([...current, ...skillIds])]);
    return text;
  };
  /**
   * Moves a sent prompt into the composer; the transcript ends with it. A text
   * that was sent for it before without reaching the server goes on.
   */
  const startEdit = (message: HarnessMessage) => {
    const sessionId = input.chat.activeSessionId;
    if (!sessionId) return;
    const unsent = takeBack({ sessionId, messageId: message.id });
    setEditing({
      messageId: message.id,
      bubbleKey: messageRenderKey(message),
      sessionId,
      text: unsent || message.content,
      attachments: [],
    });
  };
  const markSending = (messageId: string) => {
    setEditing((current) =>
      current?.messageId === messageId
        ? { ...current, sending: true }
        : current,
    );
  };
  const latestEdit = useLatest(editing);
  /**
   * An edit that did not reach the server goes on in the composer, with the
   * files that were not uploaded. Closed meanwhile, its text waits for the next
   * edit of that prompt.
   */
  const reopen = (target: EditTarget, files: ComposerAttachment[]) => {
    if (latestEdit()?.messageId !== target.messageId) return;
    const text = takeBack(target);
    setEditing(
      (current) =>
        current && {
          ...current,
          sending: false,
          text: joinDraft(current.text, text),
          attachments: [...files, ...current.attachments],
        },
    );
  };
  const finish = (messageId: string) => {
    setEditing((current) =>
      current?.messageId === messageId ? null : current,
    );
  };
  return {
    ...{ activeEdit, setEditing, setComposerText, setComposerAttachments },
    ...{ startEdit, markSending, reopen, finish },
  };
}

/** File mentions in the workspace on screen; a newer search wins. */
function useMentionSearch(
  client: ComposerInputClient | null,
  navigator: ChatNavigator,
) {
  const generation = useRef(0);
  return useCallback(
    async (query: string) => {
      const request = ++generation.current;
      const selectedId = navigator.workspaceId;
      const fileQuery = mentionFileSearchQuery(query);
      if (!client || !selectedId || fileQuery === null)
        return filterMentionCandidates(query, []);
      try {
        const result = await client.files.findFiles(selectedId, fileQuery);
        if (
          request !== generation.current ||
          selectedId !== navigator.workspaceId
        )
          return [];
        const paths = result.error
          ? []
          : result.paths.filter((path) => path.startsWith("/workspace/"));
        return filterMentionCandidates(query, paths);
      } catch {
        return request === generation.current
          ? filterMentionCandidates(query, [])
          : [];
      }
    },
    [client, navigator],
  );
}

/** Runs an outgoing-message action; a failure becomes a toast. */
async function queueAction(
  title: string,
  action: () => Promise<void>,
): Promise<void> {
  try {
    await action();
  } catch (cause) {
    showToast({
      title,
      message: errorMessage(cause, "Please try again."),
      tone: "error",
    });
  }
}

/**
 * The outgoing messages of the chat: queued steers and scheduled messages. What
 * is taken out of the queue to go on with it comes back through the draft.
 */
function outgoingQueue(
  controller: ComposerInputController,
  input: ComposerInput,
  sending: readonly HarnessSteer[],
): ComposerQueue {
  const { steers } = input.chat;
  return {
    steers,
    // The queue tells of a message sooner than the answer to its request.
    sending: sending.filter(
      ({ content }) => !steers.some((steer) => steer.content === content),
    ),
    scheduled: input.chat.scheduled,
    canSendNow: !input.chatUnavailable,
    onWithdrawSteer: (id) =>
      queueAction("Couldn’t withdraw the message", () =>
        controller.withdrawSteer(id),
      ),
    onSendNow: (id) =>
      queueAction("Couldn’t send the message", () =>
        controller.sendScheduledNow(id),
      ),
    onReschedule: (id, sendAt) =>
      queueAction("Couldn’t change the time", () =>
        controller.reschedule(id, sendAt),
      ),
    onEdit: (id) =>
      queueAction("Couldn’t edit the message", () =>
        controller.withdrawScheduled(id),
      ),
    onDelete: (id) =>
      queueAction("Couldn’t delete the message", () =>
        controller.deleteScheduled(id),
      ),
  };
}

const noticeOf = ({ messages }: ChatControllerSnapshot) => runNotice(messages);

function sameNotice(
  left: ReturnType<typeof runNotice>,
  right: ReturnType<typeof runNotice>,
): boolean {
  return left && right ? sameFields(left, right) : left === right;
}

/** The queue and the run notice above the composer, once the chat is shown. */
function useQueueAndNotice(input: ComposerInput): {
  outgoing?: ComposerQueue;
  notice?: ComposerNotice;
} {
  const { controller, navigationReady, offline, outbox, chat } = input;
  const chatKey = chat.activeSessionId ?? newChatOf(chat.workspaceId ?? "");
  // Offline the transcript is the saved one.
  const sending = useSyncExternalStore(outbox.subscribe, () =>
    offline ? outbox.allSending(chatKey) : outbox.sending(chatKey),
  );
  // Failed and stopped runs show above the composer, as in the webapp.
  const notice = useChatPart(input.transcript, noticeOf, sameNotice);
  if (!controller || !navigationReady) return {};
  const outgoing = outgoingQueue(controller, input, sending);
  if (offline) return { outgoing };
  return {
    outgoing,
    notice: { notice, onDismiss: (id) => controller.dismissNotice(id) },
  };
}

/** The chat on screen, as the outbox names it. */
function chatOnScreen(context: ComposerContext): string {
  return context.activeSessionId ?? newChatOf(context.workspace?.id ?? "");
}

/** Says why a message of `chat` was not sent, also when another one shows. */
function reportUnsent(
  context: ComposerContext,
  chat: string,
  error: unknown,
): void {
  // Without a run only after a stop: the draft has the text again.
  if (error instanceof MessageWaits || isNoActiveRun(error)) return;
  if (chatOnScreen(context) === chat) context.setError(deliveryError(error));
  else
    showToast({
      title: "Message not sent",
      message: deliveryError(error),
      tone: "error",
    });
}

/**
 * Takes a submission out of the composer until `request` sent it. What does not
 * get through goes back to its chat's draft with its skills, and its files with
 * it unless they were uploaded (the text names them then).
 */
function useSubmissions(context: () => ComposerContext) {
  /** Chats whose last message is still on its way. */
  const busy = useRef(new Set<string>());
  return useCallback(
    async (
      submission: ComposerSubmission,
      request: (context: ComposerContext, onNoted: () => void) => Promise<void>,
    ): Promise<void> => {
      const current = context();
      const chat = chatOnScreen(current);
      const { text, skillIds } = submission;
      const held = current.outbox.hold(chat, text, skillIds);
      const giveBack = (error: unknown) => {
        const now = context();
        if (held.giveBack() && chatOnScreen(now) === chat)
          now.setAttachments((files) => [...submission.attachments, ...files]);
        reportUnsent(now, chat, error);
      };
      if (busy.current.has(chat)) {
        giveBack(new Error("Your last message is still on its way."));
        return;
      }
      busy.current.add(chat);
      current.setError(null);
      try {
        await request(current, held.release);
        held.release();
      } catch (error) {
        giveBack(error);
      } finally {
        busy.current.delete(chat);
      }
    },
    [context],
  );
}

/**
 * What the composer submits: sending (or steering), editing a sent prompt,
 * "Send later", the queue of outgoing messages, run notices and mentions.
 */
export function useChatComposer(input: ComposerInput) {
  const edit = usePromptEdit(input);
  const latest = useLatest(input);
  const context = useCallback((): ComposerContext => {
    const current = latest();
    return { ...current, activeSessionId: current.chat.activeSessionId };
  }, [latest]);
  const submit = useSubmissions(context);
  const send = useCallback(
    (submission: ComposerSubmission) =>
      submit(submission, (current, onNoted) =>
        sendSubmission(current, submission, onNoted),
      ),
    [submit],
  );
  /** Sends the edited prompt: the chat restarts from it. */
  const submitEdit = async (submission: ComposerSubmission) => {
    const target = edit.activeEdit;
    if (!target) return;
    const current = context();
    const held = current.outbox.hold(
      editOf(target.sessionId, target.messageId),
      submission.text,
      submission.skillIds,
    );
    edit.markSending(target.messageId);
    current.setError(null);
    try {
      await submitPromptEdit(current, target, submission, held.release);
    } catch (error) {
      edit.reopen(target, held.giveBack() ? submission.attachments : []);
      reportUnsent(context(), target.sessionId, error);
      return;
    }
    edit.finish(target.messageId);
    await finishPromptEdit(current);
  };
  const scheduleDraft = useCallback(
    (submission: ComposerSubmission, sendAt: Date) =>
      submit(submission, (current, onNoted) =>
        scheduleSubmission(current, submission, sendAt, onNoted),
      ),
    [submit],
  );
  return {
    activeEdit: edit.activeEdit,
    ...{ setEditing: edit.setEditing, setComposerText: edit.setComposerText },
    setComposerAttachments: edit.setComposerAttachments,
    searchMentions: useMentionSearch(input.client, input.navigator),
    ...{ send, startEdit: edit.startEdit, submitEdit, scheduleDraft },
    ...useQueueAndNotice(input),
  };
}
