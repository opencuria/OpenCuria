import type {
  GitFileRequest,
  GitOperationRequest,
  RawGitCommitDetailsResponse,
  RawGitFileContent,
  RawGitHistoryResponse,
  RawGitOperationSuccess,
  RawGitRepoResponse,
  RawGitReposResponse,
} from "@opencuria/chat-core/gitTypes";
import { GIT_HISTORY_LIMIT } from "@opencuria/chat-core/gitModel";
import type { WorkspaceFileLink } from "@opencuria/chat-core/workspaceFiles";
import type { ApiClient } from "./api";
import { fileLinkError, workspaceFileLink } from "./files";
import type { RealtimeClient } from "./realtime";
import { nonEmpty } from "@opencuria/chat-core/text";

const GIT = "/workspaces/{workspace_id}/git/" as const;

function at(workspaceId: string) {
  return { workspace_id: workspaceId };
}

/**
 * REST git integration of one workspace (same contract as the webapp). The
 * runner protocol owns the repository payloads the backend passes through.
 */
export function createGitApi(api: () => ApiClient) {
  return { ...gitRepoApi(api), ...gitFileApi(api) };
}

/** Repositories, history, commits and typed mutations. */
function gitRepoApi(api: () => ApiClient) {
  return {
    /** Light repo summaries (no branches/commits/changes). */
    repos: async (workspaceId: string, signal?: AbortSignal) =>
      (await api().get(`${GIT}repos/`, {
        path: at(workspaceId),
        signal,
      })) as RawGitReposResponse,
    /** Full single-repo snapshot (status, branches, remotes, recent history). */
    repo: async (workspaceId: string, repoPath: string, signal?: AbortSignal) =>
      (await api().get(`${GIT}repo/`, {
        path: at(workspaceId),
        query: { repo_path: repoPath },
        signal,
      })) as RawGitRepoResponse,
    history: async (
      workspaceId: string,
      repoPath: string,
      options: { limit?: number; skip?: number; branch?: string } = {},
      signal?: AbortSignal,
    ) =>
      (await api().get(`${GIT}history/`, {
        path: at(workspaceId),
        query: {
          repo_path: repoPath,
          history_limit: options.limit ?? GIT_HISTORY_LIMIT,
          history_skip: options.skip ?? 0,
          ...(options.branch ? { branch: options.branch } : {}),
        },
        signal,
      })) as RawGitHistoryResponse,
    commitDetails: async (
      workspaceId: string,
      repoPath: string,
      hash: string,
      signal?: AbortSignal,
    ) =>
      (await api().get(`${GIT}commits/{commit_hash}/`, {
        path: { workspace_id: workspaceId, commit_hash: hash },
        query: { repo_path: repoPath },
        signal,
      })) as RawGitCommitDetailsResponse,
    /** Typed mutation; HTTP 409 merge conflicts still carry a fresh snapshot. */
    operation: async (
      workspaceId: string,
      payload: GitOperationRequest,
      signal?: AbortSignal,
    ) =>
      (await api().post(`${GIT}operation/`, {
        path: at(workspaceId),
        body: payload,
        signal,
      })) as RawGitOperationSuccess,
    /** Small-model commit subject for staged (else all) changes. */
    commitMessage: (
      workspaceId: string,
      repoPath: string,
      signal?: AbortSignal,
    ) =>
      api().post(`${GIT}commit-message/`, {
        path: at(workspaceId),
        body: { repo_path: repoPath },
        signal,
      }),
  };
}

function fileQuery(file: GitFileRequest) {
  return { repo_path: file.repoPath, path: file.path, revision: file.revision };
}

/** Both sides of files: contents and signed streaming links. */
function gitFileApi(api: () => ApiClient) {
  return {
    /** One file side: `index`, `worktree`, `head` or a commit-ish. */
    fileContent: async (
      workspaceId: string,
      file: GitFileRequest,
      signal?: AbortSignal,
    ) =>
      (await api().get(`${GIT}file-content/`, {
        path: at(workspaceId),
        query: fileQuery(file),
        signal,
      })) as RawGitFileContent,
    /**
     * Signed streaming link to one file side, any size up to the transfer
     * limit; null when that side has no such file.
     */
    fileLink: async (
      workspaceId: string,
      file: GitFileRequest,
      signal?: AbortSignal,
    ): Promise<WorkspaceFileLink | null> => {
      const response = await api().get(`${GIT}file-link/`, {
        path: at(workspaceId),
        query: fileQuery(file),
        signal,
      });
      const entry = response.files[0];
      if (entry?.error === "file_not_found") return null;
      if (!entry || entry.error)
        throw fileLinkError(nonEmpty(entry?.error) ?? "file_unreadable");
      return workspaceFileLink(
        entry,
        response.expires_at,
        api().getContext().baseUrl,
      );
    },
  };
}

/**
 * Interactive PTY of one workspace. `start` dispatches the runner task; the
 * session id arrives as `terminal:started` on the workspace room. The server
 * binds the shell to this client's connection and closes it when that ends.
 * Input and output are base64 encoded bytes.
 */
export function createTerminalApi(
  api: () => ApiClient,
  realtime: RealtimeClient,
) {
  return {
    start: (
      workspaceId: string,
      cols = 80,
      rows = 24,
      signal?: AbortSignal,
    ) => {
      const clientId = realtime.connectionId;
      return api().post("/workspaces/{workspace_id}/terminal/", {
        path: at(workspaceId),
        body: {
          cols,
          rows,
          ...(clientId == null ? {} : { client_id: clientId }),
        },
        signal,
      });
    },
    input: (workspaceId: string, terminalId: string, data: string) =>
      realtime.emit("frontend:terminal_input", {
        workspace_id: workspaceId,
        terminal_id: terminalId,
        data,
      }),
    resize: (
      workspaceId: string,
      terminalId: string,
      cols: number,
      rows: number,
    ) =>
      realtime.emit("frontend:terminal_resize", {
        workspace_id: workspaceId,
        terminal_id: terminalId,
        cols,
        rows,
      }),
    close: (workspaceId: string, terminalId: string) =>
      realtime.emit("frontend:terminal_close", {
        workspace_id: workspaceId,
        terminal_id: terminalId,
      }),
  };
}
