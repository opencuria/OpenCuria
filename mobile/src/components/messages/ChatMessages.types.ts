import type React from "react";
import type { HarnessMessage, HarnessPart } from "@opencuria/chat-core/harness";
import type { PublishedAppReference } from "@opencuria/chat-core/publishedApps";
import type { ChatMediaResolver } from "../useWorkspaceMedia";

/*
 * Callbacks the transcript hands down to its rows, blocks and cards. Each
 * component lists the ones it takes in its own props.
 */

/** Edits a sent prompt; the host moves it into the composer. */
export type EditMessage = (message: HarnessMessage) => void;
export type ForkMessage = (messageId: string) => void | Promise<void>;
export type CopyMessage = (
  message: HarnessMessage,
  text: string,
) => void | Promise<void>;
export type OpenSubtask = (childSessionId: string) => void;
export type RequestPartDetail = (
  sessionId: string,
  partId: string,
) => Promise<HarnessPart | undefined>;
export type OpenFile = (path: string) => void;
/** Renders an app the agent sent to the phone, e.g. with an install button. */
export type RenderPublishedApp = (
  app: PublishedAppReference,
) => React.ReactNode;

/** What a part's detail needs: lazy detail loading, media and file links. */
export interface PartDetailProps {
  onRequestPartDetail?: RequestPartDetail | undefined;
  resolveMedia?: ChatMediaResolver | undefined;
  onOpenFile?: OpenFile | undefined;
  mediaVisible?: boolean;
  mediaScopeKey?: string | number | undefined;
}
