import type React from "react";
import { GitPanel } from "./git/GitPanel";
import { DesktopPanel } from "./desktop/DesktopPanel";
import { FilesPanel } from "./files/FilesPanel";
import { TerminalPanel } from "./terminal/TerminalPanel";
import type { WorkspaceToolId, WorkspaceToolProps } from "./types";

/** One panel per tools-sheet section. */
export const TOOL_PANELS: Record<
  WorkspaceToolId,
  React.ComponentType<WorkspaceToolProps>
> = {
  git: GitPanel,
  desktop: DesktopPanel,
  terminal: TerminalPanel,
  files: FilesPanel,
};
