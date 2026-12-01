import { useEffect, useMemo, useRef } from "react";

import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ChatMediaResolver } from "../../components/useWorkspaceMedia";
import type { OfflineAccount } from "../../offline/offlineStore";
import { MediaCache } from "../../platform/media";
import { clearPickedPhotoCache } from "../../platform/pickers";

/**
 * The workspace's media cache and the resolver the transcript uses. Pictures
 * come from the workspace and are saved with the chat; offline, or while the
 * workspace is stopped, the saved copy shows. Large media wait for a tap
 * (`describe`).
 */
export function useChatMedia({
  client,
  workspaceId,
  organizationId,
  saved,
  offline,
  activeSessionId,
  registerResource,
}: {
  client: OpenCuriaClient | null;
  workspaceId: string | null;
  organizationId: string | null | undefined;
  saved: OfflineAccount | null;
  offline: boolean;
  activeSessionId: string | null;
  registerResource: (dispose: () => void) => () => void;
}): { media: MediaCache | null; resolveMedia: ChatMediaResolver } {
  const savedRef = useRef(saved);
  savedRef.current = saved;
  const offlineRef = useRef(offline);
  offlineRef.current = offline;
  const activeSessionRef = useRef(activeSessionId);
  activeSessionRef.current = activeSessionId;

  const media = useMemo(
    () =>
      client && workspaceId
        ? new MediaCache(
            client,
            workspaceId,
            `${client.api.baseUrl}:${organizationId ?? ""}`,
          )
        : null,
    [client, workspaceId, organizationId],
  );
  useEffect(() => {
    if (!media) return;
    const dispose = () => {
      void media.dispose();
      clearPickedPhotoCache();
    };
    const unregister = registerResource(dispose);
    return () => {
      unregister();
      dispose();
    };
  }, [media, registerResource]);

  const resolveMedia = useMemo<ChatMediaResolver>(() => {
    /** Finds the copy saved with the chat shown when it was called. */
    const savedCopy = (path: string) => {
      const sessionId = activeSessionRef.current;
      const account = savedRef.current;
      return () =>
        sessionId && account
          ? account.media(sessionId, path).catch(() => null)
          : Promise.resolve(null);
    };
    const resolve = async (path: string) => {
      const sessionId = activeSessionRef.current;
      const account = savedRef.current;
      const saved = savedCopy(path);
      if (offlineRef.current) {
        const uri = await saved();
        if (uri) return uri;
        throw Object.assign(
          new Error("This picture is not saved on this device."),
          { retryable: false },
        );
      }
      if (!media) throw new Error("No workspace selected");
      try {
        const pinned = await media.resolvePinned(path);
        if (sessionId && account)
          void account
            .saveMedia(sessionId, path, pinned.uri)
            .catch(() => undefined);
        return pinned;
      } catch (cause) {
        const uri = await saved();
        if (uri) return uri;
        throw cause;
      }
    };
    // Without the workspace, saved copies show as they are.
    const describe = async (path: string) => {
      const saved = savedCopy(path);
      if (offlineRef.current) return null;
      if (!media) throw new Error("No workspace selected");
      try {
        return await media.describe(path);
      } catch (cause) {
        if (await saved()) return null;
        throw cause;
      }
    };
    return Object.assign(resolve, { describe });
  }, [media]);

  return { media, resolveMedia };
}
