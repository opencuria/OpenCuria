/**
 * Contracts of the shared `GitController`: the REST and preference ports
 * adapters implement and the immutable snapshot they observe.
 */

import { shallowGitRepo } from "./gitModel";
import type {
  GitCommitDetails,
  GitFileRevision,
  GitOperationRequest,
  GitRepo,
  GitRepoSummary,
  RawGitCommitDetailsResponse,
  RawGitCommitMessageResponse,
  RawGitFileContent,
  RawGitHistoryResponse,
  RawGitOperationSuccess,
  RawGitRepoResponse,
  RawGitReposResponse,
} from "./gitTypes";
import type { WorkspaceFileLink } from "./workspaceFiles";

/** REST port; `createGitApi` of `@opencuria/client/workspaceTools` implements it. */
export interface GitTransport {
  repos(workspaceId: string): Promise<RawGitReposResponse>;
  repo(workspaceId: string, repoPath: string): Promise<RawGitRepoResponse>;
  history(
    workspaceId: string,
    repoPath: string,
    options: { limit?: number; skip?: number; branch?: string },
  ): Promise<RawGitHistoryResponse>;
  commitDetails(
    workspaceId: string,
    repoPath: string,
    hash: string,
  ): Promise<RawGitCommitDetailsResponse>;
  operation(
    workspaceId: string,
    payload: GitOperationRequest,
  ): Promise<RawGitOperationSuccess>;
  commitMessage(
    workspaceId: string,
    repoPath: string,
  ): Promise<RawGitCommitMessageResponse>;
  fileContent(
    workspaceId: string,
    repoPath: string,
    path: string,
    revision: GitFileRevision,
  ): Promise<RawGitFileContent>;
  /** Streaming link to one file side; null when that side has no file. */
  fileLink(
    workspaceId: string,
    repoPath: string,
    path: string,
    revision: GitFileRevision,
  ): Promise<WorkspaceFileLink | null>;
}

/** Feedback for a finished action; clients show it as a toast. */
export interface GitNotice {
  tone: "success" | "info" | "warning" | "error";
  title: string;
  message?: string;
}

/**
 * Last selected repository path of this workspace; failures are ignored.
 * @internal Exported for its tests.
 */
export interface GitSelectionStore {
  load(): Promise<string | null>;
  save(path: string): Promise<void>;
}

export interface GitControllerPorts {
  notify(notice: GitNotice): void;
  selection: GitSelectionStore;
}

/** Immutable state published to the Git panel. */
export interface GitSnapshot {
  repos: GitRepoSummary[];
  /** Full details keyed by repo path, loaded lazily. */
  repoDetails: Readonly<Record<string, GitRepo>>;
  detailsLoading: Readonly<Record<string, boolean>>;
  selectedRepoId: string;
  /** First load of the summaries. */
  loading: boolean;
  /** Summaries arrived at least once, so an empty list means no repositories. */
  loaded: boolean;
  /** Load error while no repository is known yet. */
  error: string | null;
  /** Label of the running mutation; mutations are serialized. */
  busyOperation: string | null;
  /** The last finished mutation ended in a merge conflict (snapshot applied). */
  lastConflict: boolean;
  generatingCommitMessage: boolean;
  historyLoading: boolean;
  expandedCommitHash: string | null;
  /** Commit details keyed by `commitDetailsKey(repoPath, hash)`. */
  commitDetails: Readonly<Record<string, GitCommitDetails>>;
  commitDetailsLoading: Readonly<Record<string, boolean>>;
  commitDetailsError: Readonly<Record<string, string | null>>;
}

export const INITIAL_GIT_SNAPSHOT: GitSnapshot = {
  repos: [],
  repoDetails: {},
  detailsLoading: {},
  selectedRepoId: "",
  loading: false,
  loaded: false,
  error: null,
  busyOperation: null,
  lastConflict: false,
  generatingCommitMessage: false,
  historyLoading: false,
  expandedCommitHash: null,
  commitDetails: {},
  commitDetailsLoading: {},
  commitDetailsError: {},
};

/** The selected repository, falling back to its summary until details load. */
export function selectedGitRepo(snapshot: GitSnapshot): GitRepo | null {
  const summary = snapshot.repos.find(
    (repo) => repo.id === snapshot.selectedRepoId,
  );
  if (!summary) return null;
  return snapshot.repoDetails[summary.path] ?? shallowGitRepo(summary);
}
