import { useRef, useState } from "react";
import { Alert } from "react-native";

import type {
  HarnessConversation,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { errorMessage } from "@opencuria/client/failures";
import type { ChatController } from "../state/chat/chatController";

interface ActionInput {
  client: OpenCuriaClient | null;
  controller: Pick<ChatController, "rename" | "refresh"> | null;
  workspaceId: string | null;
  loadOverview: (background?: boolean) => Promise<void>;
  setError: (error: string | null) => void;
  setSheet: (sheet: string | null) => void;
}

/** Answers a gate once; a second tap while it is on its way is ignored. */
function useGateActions({ setError }: ActionInput) {
  const [resolving, setResolving] = useState<Set<string>>(new Set());
  const resolvingIds = useRef(new Set<string>());
  const gateAction = async (id: string, action: () => Promise<void>) => {
    if (resolvingIds.current.has(id)) return;
    resolvingIds.current.add(id);
    setResolving((previous) => new Set(previous).add(id));
    try {
      await action();
      setError(null);
    } catch (cause) {
      setError(errorMessage(cause, "Could not resolve this request."));
      throw cause;
    } finally {
      resolvingIds.current.delete(id);
      setResolving((previous) => {
        const next = new Set(previous);
        next.delete(id);
        return next;
      });
    }
  };
  return { resolving, gateAction };
}

/** Renaming a conversation in its sheet. */
function useRename({
  controller,
  loadOverview,
  setError,
  setSheet,
}: ActionInput) {
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [renaming, setRenaming] = useState(false);
  const rename = (item: HarnessConversation | HarnessSession) => {
    setRenameId("id" in item ? item.id : item.session_id);
    setRenameText(item.title);
    setSheet("rename");
  };
  const saveRename = async () => {
    if (!controller || !renameId || !renameText.trim()) return;
    setRenaming(true);
    try {
      await controller.rename(renameId, renameText.trim());
      await loadOverview(true);
      setSheet(null);
      setError(null);
    } catch (cause) {
      setError(errorMessage(cause, "Could not rename conversation."));
    } finally {
      setRenaming(false);
    }
  };
  return { rename, renameText, setRenameText, renaming, saveRename };
}

/** One change of a listed conversation. */
interface ListChange {
  conversation: HarnessConversation;
  /** The error shown when it fails. */
  failure: string;
  request: (client: OpenCuriaClient) => Promise<unknown>;
  /** After it succeeded and the lists reloaded. */
  done?: () => void;
}

/** Deleting and read markers of the listed conversations, one at a time. */
function useListActions(input: ActionInput) {
  const { client, controller, workspaceId, loadOverview, setError } = input;
  const [actionBusy, setActionBusy] = useState(false);
  /** Runs one list change; the open chat and the lists reload after it. */
  const change = async ({
    conversation,
    failure,
    request,
    done,
  }: ListChange) => {
    if (!client || actionBusy) return;
    setActionBusy(true);
    try {
      await request(client);
      if (conversation.workspace_id === workspaceId)
        await controller?.refresh();
      await loadOverview(true);
      done?.();
      setError(null);
    } catch (cause) {
      setError(errorMessage(cause, failure));
    } finally {
      setActionBusy(false);
    }
  };
  const deleteConversation = (conversation: HarnessConversation) =>
    change({
      conversation,
      failure: "Could not delete conversation.",
      request: (api) => api.harness.deleteSession(conversation.session_id),
      done: () => {
        input.setSheet(null);
      },
    });
  const markConversation = (conversation: HarnessConversation) =>
    change({
      conversation,
      failure: "Could not update conversation status.",
      request: (api) =>
        conversation.unread
          ? api.harness.markRead(conversation.session_id)
          : api.harness.markUnread(conversation.session_id),
    });
  return { actionBusy, deleteConversation, markConversation };
}

/** Asks before a chat and its history are deleted. */
function confirmDeletion(
  item: HarnessConversation,
  deleteConversation: (item: HarnessConversation) => Promise<void>,
): void {
  Alert.alert(
    "Delete conversation?",
    `Delete “${item.title || "New chat"}” and its history? This cannot be undone.`,
    [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete",
        style: "destructive",
        onPress: () => {
          void deleteConversation(item);
        },
      },
    ],
  );
}

/** Gate answers, renaming, deleting and read markers of conversations. */
export function useConversationActions(input: ActionInput) {
  const list = useListActions(input);
  return {
    ...useGateActions(input),
    ...useRename(input),
    ...list,
    confirmDelete: (item: HarnessConversation) => {
      confirmDeletion(item, list.deleteConversation);
    },
  };
}
