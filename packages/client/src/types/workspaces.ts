/** Workspaces, their files and image captures. */

import type { components } from "@opencuria/chat-core/generated/openapi";

type Schemas = components["schemas"];

/** Last observed filesystem usage inside a workspace (`/workspace`). */
export type WorkspaceDiskUsage = Schemas["WorkspaceDiskUsageOut"];

/**
 * The image version a workspace is (or is being) based on.
 * @internal Production code reads it through `Workspace`; tests build it.
 */
export type ImageVersionRef = Schemas["ImageVersionRefOut"];

/** Workspace as returned by `GET /workspaces/`. */
export type Workspace = Schemas["WorkspaceOut"];

/** Control-plane workspace state; separate from observed guest power state. */
export type WorkspaceStatus = Schemas["WorkspaceStatus"];

/** The blocking lifecycle operation running against a workspace. */
export type WorkspaceOperation = Schemas["WorkspaceOperation"];

/** A background process of a workspace. */
export type WorkspaceProcess = Schemas["ProcessOut"];

/** Create input; the client sends `image_id` as `image_instance_id`. */
export type WorkspaceCreateInput = Omit<
  Schemas["WorkspaceCreateIn"],
  "image_instance_id"
> & {
  /** Image instance to start from; sent as `image_instance_id`. */
  image_id: string;
};

export type WorkspaceCreateResult = Schemas["WorkspaceCreateOut"];

export type WorkspaceUpdateInput = Schemas["WorkspaceUpdateIn"];

/** PATCH result; credential sync may still be pending on the runner. */
export type WorkspaceUpdateResult = Schemas["WorkspaceUpdateOut"];

export type WorkspaceTask = Schemas["TaskOut"];

export type WorkspaceRecreateResult = Schemas["WorkspaceRecreateOut"];

/** Capture as a new image (`name`) or as the next version of `captured_image_id`. */
export type ImageCaptureInput = Schemas["ImageInstanceCreateIn"];

export type ImageCaptureResult = Schemas["ImageInstanceCreateOut"];

/** Workspace from the latest version of a captured image; runner and resources come from it. */
export type CapturedImageWorkspaceInput =
  Schemas["WorkspaceFromImageInstanceIn"];

export interface FileEntry {
  name: string;
  path: string;
  type: "file" | "directory";
  size: number;
  [key: string]: unknown;
}

export interface FileListResult {
  workspace_id: string;
  request_id: string;
  path: string;
  entries: FileEntry[];
  error?: string;
}

interface FileFindPath {
  /** Full workspace-absolute path returned by the runner (never just a name). */
  path: string;
  name: string;
}

/** Actual runner/backend Socket.IO payload shape. */
export interface FileFindResultEvent {
  workspace_id: string;
  request_id: string;
  query: string;
  paths: FileFindPath[];
  truncated: boolean;
  error?: string;
}

/** Public client result; paths are normalized to full workspace-absolute strings. */
export interface FileFindResult extends Omit<FileFindResultEvent, "paths"> {
  paths: string[];
}
