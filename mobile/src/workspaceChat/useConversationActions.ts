import { useRef, useState } from "react";
import { Alert } from "react-native";

import type {
  HarnessConversation,
  HarnessSession,
} from "@opencuria/chat-core/harness";
import type { OpenCuriaClient } from "@opencuria/client/client";
import { errorMessage } from "../state/errors";
import type { ChatController } from "../state/chat/chatController";

/** Gate answers, renaming, deleting and read markers of conversations. */
export function useConversationActions({
  client,
  controller,
  workspaceId,
  loadOverview,
  setError,
  setSheet,
}: {
  client: OpenCuriaClient | null;
  controller: ChatController | null;
  workspaceId: string | null;
  loadOverview: (background?: boolean) => Promise<void>;
  setError: (error: string | null) => void;
  setSheet: (sheet: string | null) => void;
}) {
  const [actionBusy, setActionBusy] = useState(false);
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [resolving, setResolving] = useState<Set<string>>(new Set());
  const resolvingIds = useRef(new Set<string>());

  /** Answers a gate once; a second tap while it is on its way is ignored. */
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

  const deleteConversation = async (conversation: HarnessConversation) => {
    if (!client || actionBusy) return;
    setActionBusy(true);
    try {
      await client.harness.deleteSession(conversation.session_id);
      if (conversation.workspace_id === workspaceId)
        await controller?.refresh();
      await loadOverview(true);
      setSheet(null);
      setError(null);
    } catch (cause) {
      setError(errorMessage(cause, "Could not delete conversation."));
    } finally {
      setActionBusy(false);
    }
  };
  /** Asks before a chat and its history are deleted. */
  const confirmDelete = (item: HarnessConversation) => {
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
  };

  const markConversation = async (conversation: HarnessConversation) => {
    if (!client || !conversation || actionBusy) return;
    setActionBusy(true);
    try {
      if (conversation.unread)
        await client.harness.markRead(conversation.session_id);
      else await client.harness.markUnread(conversation.session_id);
      if (conversation.workspace_id === workspaceId)
        await controller?.refresh();
      await loadOverview(true);
      setError(null);
    } catch (cause) {
      setError(errorMessage(cause, "Could not update conversation status."));
    } finally {
      setActionBusy(false);
    }
  };

  return {
    actionBusy,
    resolving,
    gateAction,
    rename,
    renameText,
    setRenameText,
    renaming,
    saveRename,
    confirmDelete,
    deleteConversation,
    markConversation,
  };
}
