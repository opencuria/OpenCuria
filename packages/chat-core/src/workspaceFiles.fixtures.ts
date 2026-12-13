/**
 * Complete workspace file links for tests;
 * each test overrides what it checks.
 */
import type { WorkspaceFileLink } from "./workspaceFiles";

/** @internal Test fixture. */
export function buildWorkspaceFileLink(
  overrides: Partial<WorkspaceFileLink> = {},
): WorkspaceFileLink {
  const path = overrides.path ?? "/workspace/file.txt";
  return {
    path,
    name: path.split("/").pop() ?? path,
    type: "file",
    size: 0,
    modifiedAt: 0,
    kind: "text",
    mimeType: "text/plain",
    contentUrl: `https://server.test/files${path}`,
    downloadUrl: `https://server.test/files${path}?download=1`,
    thumbnailUrl: "",
    expiresAt: 0,
    ...overrides,
  };
}
