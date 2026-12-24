import { useEffect, useMemo } from "react";
import { AppState } from "react-native";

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
import { sameFields } from "../state/same";
import { appScope } from "../state/session/accountScope";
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
}

/** The live chat controller of one client, disposed with it or the session. */
function useController(
  client: OpenCuriaClient | null,
  registerResource: SourceInput["registerResource"],
  onRunSent: SourceInput["onRunSent"],
): ChatController | null {
  const latest = useLatest(onRunSent);
  const controller = useMemo(
    () =>
      client
        ? new ChatController(client, {
            isVisible: () => AppState.currentState === "active",
            onRunSent: (run, request) => latest()?.(run, request),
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
 * Where the chat on screen comes from: the server through the controller, or
 * offline the copy saved on this device for the account.
 */
export function useChatSource({
  client,
  organizationId,
  userId,
  offline,
  registerResource,
  onRunSent,
}: SourceInput) {
  const controller = useController(client, registerResource, onRunSent);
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
  const savedView = useMemo(() => new SavedChatView(saved), [saved]);
  // Offline, the chat on screen is the copy saved on this device.
  const transcript: ChatSource = offline ? savedView : (controller ?? NO_CHAT);
  return {
    controller,
    accountScope,
    hasUser,
    saved,
    savedView,
    // Tokens of a streaming reply change only the transcript, which reads it
    // itself: the screen around it does not render for each of them.
    chat: useChatPart(transcript, shellOf, sameFields),
    transcript,
  };
}
