import { useEffect, useMemo } from "react";
import { AppState } from "react-native";

import type { HarnessSession } from "@opencuria/chat-core/harness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { offlineStore } from "../offline/offlineStore";
import { SavedChatView } from "../offline/savedChats";
import { ChatController } from "../state/chat/chatController";
import {
  EMPTY_CHAT,
  type ChatControllerSnapshot,
  type ChatShell,
  type ChatSource,
} from "../state/chat/chatSnapshot";
import type { ChatControllerOptions } from "../state/chat/chatStore";
import { useChatPart } from "../state/chat/useChatPart";
import { chatDraftStore, type ChatDraftStore } from "../state/chatDrafts";
import { deliveryError } from "@opencuria/client/failures";
import { sameFields } from "../state/same";
import { appScope } from "../state/session/accountScope";
import { knowsMessageIds } from "../state/session/serverVersion";
import { showToast } from "../ui/toast";
import { useLatest } from "../ui/useLatest";

const NO_CHAT: ChatSource = {
  subscribe: () => () => undefined,
  getSnapshot: () => EMPTY_CHAT,
};

function shellOf(chat: ChatControllerSnapshot): ChatShell {
  const shell: ChatShell & Partial<ChatControllerSnapshot> = { ...chat };
  delete shell.messages;
  return shell;
}

interface SourceInput {
  client: OpenCuriaClient | null;
  organizationId: string | null | undefined;
  userId: number | undefined;
  offline: boolean;
  /** Disposed with the session's resources (sign-out, account switch). */
  registerResource: (dispose: () => void) => () => void;
  onRunSent?: ChatControllerOptions["onRunSent"];
  onMoved?: ChatControllerOptions["onMoved"];
  /** A message of an earlier start of the app runs in `chat` now. */
  onResumed?: (chat: HarnessSession, model: string) => void;
}

/** The live chat controller of one client, disposed with it or the session. */
function useController(
  { client, registerResource, onRunSent, onMoved }: SourceInput,
  drafts: ChatDraftStore,
): ChatController | null {
  const latest = useLatest({ onRunSent, onMoved, drafts });
  const controller = useMemo(
    () =>
      client
        ? new ChatController(client, {
            isVisible: () => AppState.currentState === "active",
            onRunSent: (run, request) => latest().onRunSent?.(run, request),
            onMoved: (from, to) => latest().onMoved?.(from, to),
            outbox: () => latest().drafts.outbox,
            knowsMessageIds: () => knowsMessageIds(client.instance),
          })
        : null,
    [client, latest],
  );
  useEffect(() => {
    if (!controller) return;
    const dispose = () => {
      controller.dispose();
    };
    const unregister = registerResource(dispose);
    return () => {
      unregister();
      dispose();
    };
  }, [controller, registerResource]);
  return controller;
}

/**
 * Once the server answers, it gets the messages that were on their way when the
 * app ended or the account was left.
 */
function useResumedMessages(
  controller: ChatController | null,
  drafts: ChatDraftStore,
  online: boolean,
  onResumed: SourceInput["onResumed"],
): void {
  const latest = useLatest(onResumed);
  useEffect(() => {
    if (!controller || !online) return;
    void controller.resumeMessages(
      (error) => {
        showToast({
          title: "Message not sent",
          message: deliveryError(error),
          tone: "error",
        });
      },
      (chat, model) => latest()?.(chat, model),
    );
  }, [controller, drafts, online, latest]);
}

/**
 * Where the chat on screen comes from: the server through the controller, or
 * offline the copy saved on this device for the account.
 */
export function useChatSource(input: SourceInput) {
  const { client, organizationId, userId, offline } = input;
  // The account's chats, lists and pictures saved for offline use.
  const accountScope = appScope(
    client?.api.baseUrl ?? "",
    organizationId,
    userId,
  );
  const hasUser = userId !== undefined;
  const saved = useMemo(
    () => (hasUser ? offlineStore().account(accountScope) : null),
    [hasUser, accountScope],
  );
  const drafts = useMemo(() => chatDraftStore(saved), [saved]);
  const controller = useController(input, drafts);
  useResumedMessages(controller, drafts, hasUser && !offline, input.onResumed);
  const savedView = useMemo(() => new SavedChatView(saved), [saved]);
  // Offline, the chat on screen is the copy saved on this device.
  const transcript: ChatSource = offline ? savedView : (controller ?? NO_CHAT);
  return {
    controller,
    accountScope,
    hasUser,
    saved,
    drafts,
    savedView,
    // Tokens of a streaming reply change only the transcript, which reads it
    // itself: the screen around it does not render for each of them.
    chat: useChatPart(transcript, shellOf, sameFields),
    transcript,
  };
}
