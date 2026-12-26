import {
  useCallback,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";

import { runNotice } from "@opencuria/chat-core/composerSheets";
import type { HarnessMessage } from "@opencuria/chat-core/harness";
import {
  filterMentionCandidates,
  mentionFileSearchQuery,
} from "@opencuria/chat-core/harnessMentions";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import {
  restoredDraft,
  type UnsentMessage,
} from "@opencuria/chat-core/restoredDraft";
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
import { errorMessage } from "../state/errors";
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
  setSkillIds: Dispatch<SetStateAction<string[]>>;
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
  /** Moves a sent prompt into the composer; the transcript ends with it. */
  const startEdit = (message: HarnessMessage) => {
    const sessionId = input.chat.activeSessionId;
    if (!sessionId) return;
    setEditing({
      messageId: message.id,
      bubbleKey: messageRenderKey(message),
      sessionId,
      text: message.content,
      attachments: [],
    });
  };
  /** Marks the edit of `messageId` as sent (or, failed, as editable again). */
  const markSending = (messageId: string, sending: boolean) => {
    setEditing((current) =>
      current?.messageId === messageId ? { ...current, sending } : current,
    );
  };
  const finish = (messageId: string) => {
    setEditing((current) =>
      current?.messageId === messageId ? null : current,
    );
  };
  return {
    ...{ activeEdit, setEditing, setComposerText, setComposerAttachments },
    ...{ startEdit, markSending, finish },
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

/** Puts unsent messages back below what the user is typing, with their skills. */
function restoreDraft(
  input: Pick<ComposerInput, "setDraft" | "setSkillIds">,
  messages: readonly UnsentMessage[],
): void {
  const { text, skillIds } = restoredDraft(messages);
  if (text)
    input.setDraft((current) =>
      current.trim() ? `${current.replace(/\s+$/, "")}\n\n${text}` : text,
    );
  if (skillIds.length)
    input.setSkillIds((current) => [
      ...current,
      ...skillIds.filter((id) => !current.includes(id)),
    ]);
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

/** The outgoing messages of the chat: queued steers and scheduled messages. */
function outgoingQueue(
  controller: ComposerInputController,
  input: ComposerInput,
  restoreToDraft: (messages: readonly UnsentMessage[]) => void,
): ComposerQueue {
  return {
    steers: input.chat.steers,
    scheduled: input.chat.scheduled,
    canSendNow: !input.chatUnavailable,
    onWithdrawSteer: (id) =>
      queueAction("Couldn’t withdraw the message", async () => {
        const steer = await controller.withdrawSteer(id);
        if (steer) restoreToDraft([steer]);
      }),
    onSendNow: (id) =>
      queueAction("Couldn’t send the message", () =>
        controller.sendScheduledNow(id),
      ),
    onReschedule: (id, sendAt) =>
      queueAction("Couldn’t change the time", () =>
        controller.reschedule(id, sendAt),
      ),
    onEdit: (id) =>
      queueAction("Couldn’t edit the message", async () => {
        const message = await controller.withdrawScheduled(id);
        if (message) restoreToDraft([message]);
      }),
    onDelete: (id) =>
      queueAction("Couldn’t delete the message", async () => {
        await controller.withdrawScheduled(id);
      }),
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
function useQueueAndNotice(
  input: ComposerInput,
  restoreToDraft: (messages: readonly UnsentMessage[]) => void,
): { outgoing?: ComposerQueue; notice?: ComposerNotice } {
  const { controller, navigationReady, offline } = input;
  // Failed and stopped runs show above the composer, as in the webapp.
  const notice = useChatPart(input.transcript, noticeOf, sameNotice);
  if (!controller || !navigationReady || offline) return {};
  return {
    outgoing: outgoingQueue(controller, input, restoreToDraft),
    notice: { notice, onDismiss: (id) => controller.dismissNotice(id) },
  };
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
  const sending = useRef(false);
  const send = useCallback(
    async (submission: ComposerSubmission) => {
      if (sending.current) return;
      sending.current = true;
      try {
        await sendSubmission(context(), submission);
      } finally {
        sending.current = false;
      }
    },
    [context],
  );
  /** Sends the edited prompt: the chat restarts from it. */
  const submitEdit = async (submission: ComposerSubmission) => {
    const target = edit.activeEdit;
    const current = context();
    if (target) edit.markSending(target.messageId, true);
    try {
      await submitPromptEdit(current, target, submission);
    } catch (error) {
      // The composer puts the text back into this edit.
      if (target) edit.markSending(target.messageId, false);
      throw error;
    }
    if (target) edit.finish(target.messageId);
    await finishPromptEdit(current);
  };
  const scheduleDraft = useCallback(
    (submission: ComposerSubmission, sendAt: Date) =>
      scheduleSubmission(context(), submission, sendAt),
    [context],
  );
  const restoreToDraft = useCallback(
    (messages: readonly UnsentMessage[]) => {
      restoreDraft(latest(), messages);
    },
    [latest],
  );
  return {
    activeEdit: edit.activeEdit,
    ...{ setEditing: edit.setEditing, setComposerText: edit.setComposerText },
    setComposerAttachments: edit.setComposerAttachments,
    searchMentions: useMentionSearch(input.client, input.navigator),
    ...{ send, startEdit: edit.startEdit, submitEdit, scheduleDraft },
    restoreToDraft,
    ...useQueueAndNotice(input, restoreToDraft),
  };
}
