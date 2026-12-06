import { useEffect, useMemo } from "react";

import type { OpenCuriaClient } from "@opencuria/client/client";
import type { ChatMediaResolver } from "../components/useWorkspaceMedia";
import type { OfflineAccount } from "../offline/offlineStore";
import { MediaCache } from "../platform/media";
import { clearPickedPhotoCache } from "../platform/pickers";
import { useLatest } from "../ui/useLatest";

/** What resolving reads when it runs: the chat shown and connectivity. */
interface MediaContext {
  saved: Pick<OfflineAccount, "media" | "saveMedia"> | null;
  offline: boolean;
  activeSessionId: string | null;
}

/** Finds the copy saved with the chat shown when it was called. */
function savedCopy(path: string, context: MediaContext) {
  const { activeSessionId: sessionId, saved: account } = context;
  return () =>
    sessionId && account
      ? account.media(sessionId, path).catch(() => null)
      : Promise.resolve(null);
}

/**
 * The resolver the transcript uses: pictures come from the workspace and are
 * saved with the chat; offline, or while the workspace is stopped, the saved
 * copy shows. Large media wait for a tap (`describe`).
 */
function mediaResolver(
  media: MediaCache | null,
  latest: () => MediaContext,
): ChatMediaResolver {
  const resolve = async (path: string) => {
    const context = latest();
    const saved = savedCopy(path, context);
    if (context.offline) {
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
      const { activeSessionId: sessionId, saved: account } = context;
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
    const context = latest();
    const saved = savedCopy(path, context);
    if (context.offline) return null;
    if (!media) throw new Error("No workspace selected");
    try {
      return await media.describe(path);
    } catch (cause) {
      if (await saved()) return null;
      throw cause;
    }
  };
  return Object.assign(resolve, { describe });
}

interface ChatMediaInput extends MediaContext {
  client: OpenCuriaClient | null;
  workspaceId: string | null;
  organizationId: string | null | undefined;
  registerResource: (dispose: () => void) => () => void;
}

/** The workspace's media cache and the resolver the transcript uses. */
export function useChatMedia({
  client,
  workspaceId,
  organizationId,
  registerResource,
  ...context
}: ChatMediaInput): {
  media: MediaCache | null;
  resolveMedia: ChatMediaResolver;
} {
  const latest = useLatest(context);
  // Another organization gets its own cache, even before its client arrives
  // (switching disposes the session's resources, this cache included).
  const scope = useMemo(
    () => ({ client, workspaceId, organizationId }),
    [client, workspaceId, organizationId],
  );
  const media = useMemo(
    () =>
      scope.client && scope.workspaceId
        ? new MediaCache(scope.client, scope.workspaceId)
        : null,
    [scope],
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

  const resolveMedia = useMemo(
    () => mediaResolver(media, latest),
    [media, latest],
  );
  return { media, resolveMedia };
}
