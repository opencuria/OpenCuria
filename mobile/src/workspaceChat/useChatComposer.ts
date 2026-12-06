import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from "react";

import { appendUploadMentions } from "@opencuria/chat-core/chatUploads";
import { runNotice } from "@opencuria/chat-core/composerSheets";
import type {
  HarnessId,
  HarnessMessage,
  HarnessSessionMode,
} from "@opencuria/chat-core/harness";
import {
  filterMentionCandidates,
  mentionFileSearchQuery,
} from "@opencuria/chat-core/harnessMentions";
import { messageRenderKey } from "@opencuria/chat-core/optimisticPrompts";
import type { ScheduledTask } from "@opencuria/chat-core/scheduledTasks";
import {
  formatSendTime,
  sendLaterTaskInput,
} from "@opencuria/chat-core/sendLater";
import type { OpenCuriaClient } from "@opencuria/client/client";
import type { Workspace } from "@opencuria/client/types/workspaces";
import type { ComposerAttachment } from "../platform/pickers";
import type { ComposerSubmission } from "../components/composer/ChatComposer.types";
import type {
  ComposerNotice,
  ComposerQueue,
} from "../components/composer/ComposerSheets.types";
import { uploadAttachments } from "../platform/pickers";
import { errorMessage } from "../state/errors";
import { showToast } from "../ui/toast";
import type { ChatController } from "../state/chat/chatController";
import type { ChatControllerSnapshot } from "../state/chat/chatSnapshot";
import type { DraftFollowRule } from "../state/useChatDraft";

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

/**
 * What the composer submits: sending (or steering), editing a sent prompt,
 * "Send later", the queue of outgoing messages, run notices and mentions.
 */
export function useChatComposer({
  client,
  controller,
  chat,
  offline,
  workspace,
  navigationReady,
  ready,
  activeIsSubtask,
  chatUnavailable,
  harness,
  mode,
  model,
  effort,
  setMode,
  setSkillIds,
  draft,
  setDraft,
  followDraft,
  setAttachments,
  generation,
  selectedWorkspaceRef,
  loadOverview,
  setError,
  onScheduledTask,
}: {
  client: OpenCuriaClient | null;
  controller: ChatController | null;
  chat: ChatControllerSnapshot;
  offline: boolean;
  workspace: Workspace | null;
  navigationReady: boolean;
  ready: boolean;
  activeIsSubtask: boolean;
  chatUnavailable: boolean;
  harness: HarnessId;
  mode: HarnessSessionMode;
  model: string;
  effort: string;
  setMode: (mode: HarnessSessionMode) => void;
  setSkillIds: Dispatch<SetStateAction<string[]>>;
  draft: string;
  setDraft: (update: string | ((current: string) => string)) => void;
  followDraft: (rule: DraftFollowRule | null) => () => void;
  setAttachments: (files: ComposerAttachment[]) => void;
  /** Bumped by every navigation; results for an older one are dropped. */
  generation: RefObject<number>;
  selectedWorkspaceRef: RefObject<string | null>;
  loadOverview: (background?: boolean) => Promise<void>;
  setError: (error: string | null) => void;
  onScheduledTask: (task: ScheduledTask) => void;
}) {
  const [editing, setEditing] = useState<PromptEdit | null>(null);
  const sendingRef = useRef(false);
  const searchGeneration = useRef(0);
  const onScheduledTaskRef = useRef(onScheduledTask);
  onScheduledTaskRef.current = onScheduledTask;

  /**
   * The prompt edit on screen. It ends with its chat, offline, or once its
   * bubble is gone, e.g. edited elsewhere; sent from here, it keeps the bubble.
   */
  const activeEdit =
    editing &&
    !offline &&
    editing.sessionId === chat.activeSessionId &&
    (!navigationReady ||
      chat.messages.some(
        (message) => messageRenderKey(message) === editing.bubbleKey,
      ))
      ? editing
      : null;
  useEffect(() => {
    if (editing && !activeEdit) setEditing(null);
  }, [activeEdit, editing]);
  /** Text typed into the composer: the edit on screen or the chat's draft. */
  const setComposerText = (update: string | ((current: string) => string)) => {
    if (!activeEdit) {
      setDraft(update);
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
      setAttachments(files);
      return;
    }
    setEditing((current) => current && { ...current, attachments: files });
  };

  const searchMentions = useCallback(
    async (query: string) => {
      const request = ++searchGeneration.current;
      const selectedId = selectedWorkspaceRef.current;
      if (!client || !selectedId) return filterMentionCandidates(query, []);
      const fileQuery = mentionFileSearchQuery(query);
      if (fileQuery === null) return filterMentionCandidates(query, []);
      try {
        const result = await client.files.findFiles(selectedId, fileQuery);
        if (
          request !== searchGeneration.current ||
          selectedId !== selectedWorkspaceRef.current
        )
          return [];
        const paths = result.error
          ? []
          : result.paths.filter((path) => path.startsWith("/workspace/"));
        return filterMentionCandidates(query, paths);
      } catch {
        return request === searchGeneration.current
          ? filterMentionCandidates(query, [])
          : [];
      }
    },
    [client, selectedWorkspaceRef],
  );

  const send = useCallback(
    async ({
      text,
      skillIds: usedSkills,
      attachments: files,
    }: {
      text: string;
      skillIds: string[];
      attachments: ComposerAttachment[];
    }) => {
      if (sendingRef.current) return;
      if (
        !client ||
        !controller ||
        !workspace ||
        !navigationReady ||
        !ready ||
        activeIsSubtask
      )
        throw new Error(
          "Choose an available, running workspace before sending a message.",
        );
      sendingRef.current = true;
      const ownerGeneration = generation.current;
      const ownerWorkspace = workspace.id;
      const ownerSession = chat.activeSessionId;
      const submittedDraft = draft;
      const options = {
        harnessId: harness,
        mode,
        model,
        reasoningEffort: effort,
        skillIds: usedSkills,
      };
      // The text shows while attachments upload; their mentions follow. A
      // steer goes to the queue instead.
      const dropPreview =
        files.length &&
        controller.getSnapshot().activeSession?.status !== "busy"
          ? controller.previewPrompt(text, options)
          : undefined;
      // What is typed while a new chat is created stays with that chat.
      const stopFollowing = ownerSession
        ? undefined
        : followDraft(
            (from, to) =>
              !from.sessionId &&
              Boolean(to.sessionId) &&
              to.workspaceId === ownerWorkspace,
          );
      const clearSent = () => {
        setDraft((current) =>
          current === submittedDraft || current.trim() === text ? "" : current,
        );
        setAttachments([]);
        setError(null);
      };
      try {
        const paths = files.length
          ? await uploadAttachments(client, ownerWorkspace, files)
          : [];
        if (
          ownerGeneration !== generation.current ||
          selectedWorkspaceRef.current !== ownerWorkspace ||
          controller.getSnapshot().activeSessionId !== ownerSession
        ) {
          throw new Error(
            "The workspace or conversation changed before sending. Please try again.",
          );
        }
        const prompt = appendUploadMentions(text, paths);
        if (!prompt.trim())
          throw new Error("Attach a file or enter a message first.");
        // A running agent receives the message in its current turn.
        if (controller.getSnapshot().activeSession?.status === "busy") {
          await controller.steer(prompt, options);
          if (
            ownerGeneration === generation.current &&
            selectedWorkspaceRef.current === ownerWorkspace
          )
            clearSent();
          return;
        }
        const accepted = await controller.send(prompt, options);
        if (
          ownerGeneration !== generation.current ||
          selectedWorkspaceRef.current !== ownerWorkspace
        )
          return;
        clearSent();
        setMode(accepted.mode ?? mode);
        await Promise.allSettled([
          client.harness.saveRecentModel(model, effort),
          loadOverview(true),
        ]);
      } finally {
        // Sent prompts were taken over; this only takes back an unsent one.
        dropPreview?.();
        stopFollowing?.();
        sendingRef.current = false;
      }
    },
    [
      client,
      controller,
      workspace,
      ready,
      activeIsSubtask,
      chat.activeSessionId,
      harness,
      mode,
      model,
      effort,
      draft,
      setDraft,
      followDraft,
      loadOverview,
      navigationReady,
    ],
  );

  /** Moves a sent prompt into the composer; the transcript ends with it. */
  const startEdit = (message: HarnessMessage) => {
    if (!chat.activeSessionId) return;
    setEditing({
      messageId: message.id,
      bubbleKey: messageRenderKey(message),
      sessionId: chat.activeSessionId,
      text: message.content,
      attachments: [],
    });
  };

  /** Sends the edited prompt: the chat restarts from it. */
  const submitEdit = async ({
    text,
    skillIds: usedSkills,
    attachments: files,
  }: ComposerSubmission) => {
    const target = activeEdit;
    if (!client || !controller || !workspace || !target || chatUnavailable)
      throw new Error(
        "Choose an available, running workspace before editing a message.",
      );
    const markSending = (sending: boolean) => {
      setEditing((current) =>
        current?.messageId === target.messageId
          ? { ...current, sending }
          : current,
      );
    };
    markSending(true);
    try {
      const ownerGeneration = generation.current;
      const paths = files.length
        ? await uploadAttachments(client, workspace.id, files)
        : [];
      if (
        ownerGeneration !== generation.current ||
        controller.getSnapshot().activeSessionId !== target.sessionId
      )
        throw new Error(
          "The conversation changed before sending. Please try again.",
        );
      const prompt = appendUploadMentions(text, paths);
      if (!prompt.trim())
        throw new Error("Attach a file or enter a message first.");
      await controller.edit(
        target.messageId,
        prompt,
        {
          harnessId: harness,
          mode,
          model,
          reasoningEffort: effort,
          skillIds: usedSkills,
        },
        target.sessionId,
      );
    } catch (error) {
      // The composer puts the text back into this edit.
      markSending(false);
      throw error;
    }
    setEditing((current) =>
      current?.messageId === target.messageId ? null : current,
    );
    setError(null);
    await Promise.allSettled([
      client.harness.saveRecentModel(model, effort),
      loadOverview(true),
    ]);
  };

  /**
   * "Send later": an open chat gets a scheduled message; a new chat becomes a
   * one-time scheduled task that starts it.
   */
  const scheduleDraft = useCallback(
    async (
      { text, skillIds: usedSkills, attachments: files }: ComposerSubmission,
      sendAt: Date,
    ) => {
      if (
        !client ||
        !controller ||
        !workspace ||
        !navigationReady ||
        !ready ||
        activeIsSubtask
      )
        throw new Error(
          "Choose an available, running workspace before scheduling a message.",
        );
      const ownerGeneration = generation.current;
      const ownerWorkspace = workspace.id;
      const ownerSession = chat.activeSessionId;
      const paths = files.length
        ? await uploadAttachments(client, ownerWorkspace, files)
        : [];
      if (
        ownerGeneration !== generation.current ||
        selectedWorkspaceRef.current !== ownerWorkspace ||
        controller.getSnapshot().activeSessionId !== ownerSession
      )
        throw new Error(
          "The workspace or conversation changed before scheduling. Please try again.",
        );
      const prompt = appendUploadMentions(text, paths);
      if (!prompt.trim())
        throw new Error("Attach a file or enter a message first.");
      if (ownerSession) {
        await controller.schedule(prompt, sendAt, {
          harnessId: harness,
          mode,
          model,
          reasoningEffort: effort,
          skillIds: usedSkills,
        });
      } else {
        const task = await client.scheduledTasks.create(
          sendLaterTaskInput({
            workspaceId: ownerWorkspace,
            prompt,
            at: sendAt,
            mode,
            harnessId: harness,
            model,
            reasoningEffort: effort,
            skillIds: usedSkills,
          }),
        );
        onScheduledTaskRef.current(task);
        showToast({
          title: "New chat scheduled",
          message: formatSendTime(sendAt),
          tone: "success",
        });
      }
      if (ownerGeneration === generation.current) {
        setAttachments([]);
        setError(null);
      }
    },
    [
      client,
      controller,
      workspace,
      ready,
      activeIsSubtask,
      chat.activeSessionId,
      harness,
      mode,
      model,
      effort,
      navigationReady,
    ],
  );

  /** Puts withdrawn text back below what the user is typing. */
  const restoreToDraft = useCallback(
    (texts: string[], skills?: string[]) => {
      const restored = texts.filter((text) => text.trim()).join("\n\n");
      if (restored)
        setDraft((current) =>
          current.trim()
            ? `${current.replace(/\s+$/, "")}\n\n${restored}`
            : restored,
        );
      if (skills?.length)
        setSkillIds((current) => [
          ...current,
          ...skills.filter((id) => !current.includes(id)),
        ]);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `setDraft` is stable for the chat on screen
    [],
  );

  /** Runs an outgoing-message action; a failure becomes a toast. */
  const queueAction = async (title: string, action: () => Promise<void>) => {
    try {
      await action();
    } catch (cause) {
      showToast({
        title,
        message: errorMessage(cause, "Please try again."),
        tone: "error",
      });
    }
  };

  const outgoing: ComposerQueue | undefined =
    controller && navigationReady && !offline
      ? {
          steers: chat.steers,
          scheduled: chat.scheduled,
          canSendNow: !chatUnavailable,
          onWithdrawSteer: (id) =>
            queueAction("Couldn’t withdraw the message", async () => {
              const text = await controller.withdrawSteer(id);
              if (text) restoreToDraft([text]);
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
              if (message) restoreToDraft([message.content], message.skill_ids);
            }),
          onDelete: (id) =>
            queueAction("Couldn’t delete the message", async () => {
              await controller.withdrawScheduled(id);
            }),
        }
      : undefined;
  // Failed and stopped runs show above the composer, as in the webapp.
  const runNoticeState = useMemo(
    () => runNotice(chat.messages),
    [chat.messages],
  );
  const notice: ComposerNotice | undefined =
    controller && navigationReady && !offline
      ? {
          notice: runNoticeState,
          onDismiss: (id) => controller.dismissNotice(id),
        }
      : undefined;

  return {
    activeEdit,
    setEditing,
    setComposerText,
    setComposerAttachments,
    searchMentions,
    send,
    startEdit,
    submitEdit,
    scheduleDraft,
    restoreToDraft,
    outgoing,
    notice,
  };
}
