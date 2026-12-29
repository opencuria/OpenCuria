/**
 * Workspace sharing shared by the web and native clients. An owner shares a
 * workspace with every member of its organization at one level; each level
 * includes the ones below it. The server enforces every rule; clients only
 * decide what they offer.
 */

import type { components } from "./generated/openapi";

/** How far the owner shares a workspace with the organization's members. */
export type WorkspaceSharing = components["schemas"]["WorkspaceSharing"];

/** What the signed-in user may do in a workspace. */
export type WorkspaceAccess = components["schemas"]["WorkspaceAccess"];

/** Minimal workspace fields the access rules read. */
export interface WorkspaceAccessInput {
  /** Absent on records cached before sharing existed: the owner's own. */
  access?: WorkspaceAccess;
}

const ACCESS_ORDER: readonly WorkspaceAccess[] = [
  "previews",
  "use",
  "manage",
  "owner",
];

/** Whether the user may do what *required* needs in the workspace. */
export function workspaceAllows(
  workspace: WorkspaceAccessInput,
  required: WorkspaceAccess,
): boolean {
  const access = workspace.access ?? "owner";
  return ACCESS_ORDER.indexOf(access) >= ACCESS_ORDER.indexOf(required);
}

/** Whether the workspace belongs to the signed-in user. */
export function isOwnWorkspace(workspace: WorkspaceAccessInput): boolean {
  return workspace.access === undefined || workspace.access === "owner";
}

export interface WorkspaceSharingOption {
  value: WorkspaceSharing;
  label: string;
  description: string;
}

/** The sharing levels in order, as the settings of a workspace offer them. */
export const WORKSPACE_SHARING_OPTIONS: readonly WorkspaceSharingOption[] = [
  { value: "private", label: "Private", description: "Only you can see it." },
  {
    value: "previews",
    label: "Previews",
    description: "Members can open its web previews.",
  },
  {
    value: "use",
    label: "Chats and tools",
    description:
      "Members can also use its chats, Git, desktop, terminal and files.",
  },
  {
    value: "manage",
    label: "Full access",
    description: "Members can also start, stop, edit and delete it.",
  },
];

/** Whether members reach what runs in the workspace, its credentials included. */
export function sharingReachesCredentials(sharing: WorkspaceSharing): boolean {
  return sharing === "use" || sharing === "manage";
}

/**
 * Who shared a workspace with the user ("Shared by Ada"), or null for the
 * user's own workspaces.
 */
export function sharedByLabel(
  workspace: WorkspaceAccessInput & { owner_label?: string },
): string | null {
  if (isOwnWorkspace(workspace)) return null;
  const owner = workspace.owner_label?.trim();
  return owner ? `Shared by ${owner}` : "Shared with you";
}
