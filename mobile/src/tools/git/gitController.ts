import type { OpenCuriaClient } from "@opencuria/client/client";
import { GitController } from "@opencuria/chat-core/gitController";
import type { GitNotice, GitTransport } from "@opencuria/chat-core/gitSnapshot";
import { NativeGitSelectionStorage } from "../../platform/gitSelection";
import { showToast } from "../../ui/toast";

/** Serialize preference reads/writes across controller lifetimes. */
const selectedRepos = new NativeGitSelectionStorage();

/** The parts of the client a Git controller uses. */
interface GitClient {
  api: Pick<OpenCuriaClient["api"], "getContext">;
  git: GitTransport;
}

/**
 * Shared Git controller of one workspace for the native Git panel. The
 * selected repository is remembered per server, organization and workspace.
 * @internal Exported for its tests.
 */
export function createGitController(
  client: GitClient,
  workspaceId: string,
  notify: (notice: GitNotice) => void = showToast,
): GitController {
  const { baseUrl, organizationId } = client.api.getContext();
  const scope = JSON.stringify([baseUrl, organizationId, workspaceId]);
  return new GitController(client.git, workspaceId, {
    notify,
    selection: {
      load: () => selectedRepos.load(scope),
      save: (path) => selectedRepos.save(scope, path),
    },
  });
}

const controllers = new WeakMap<OpenCuriaClient, Map<string, GitController>>();
/** Commit messages being written, kept while the panel is closed. */
export const commitDrafts = new WeakMap<GitController, string>();

/** One controller per workspace, so reopening the sheet shows data at once. */
export function gitControllerFor(
  client: OpenCuriaClient,
  workspaceId: string,
): GitController {
  let byWorkspace = controllers.get(client);
  if (!byWorkspace) {
    byWorkspace = new Map();
    controllers.set(client, byWorkspace);
  }
  let controller = byWorkspace.get(workspaceId);
  if (!controller) {
    controller = createGitController(client, workspaceId);
    byWorkspace.set(workspaceId, controller);
  }
  return controller;
}

/** Stop polling and drop cached Git state of a client (sign-out, org change). */
export function releaseGitControllers(client: OpenCuriaClient): void {
  const byWorkspace = controllers.get(client);
  controllers.delete(client);
  byWorkspace?.forEach((controller) => {
    controller.dispose();
  });
}
