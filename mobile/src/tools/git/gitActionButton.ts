import {
  bulkUnstagedGitPaths,
  currentGitBranch,
  stagedGitChanges,
} from "@opencuria/chat-core/gitModel";
import type { GitRepo } from "@opencuria/chat-core/gitTypes";

type GitActionKind = "commit" | "publish" | "sync";

/** The single source-control action button, as in VS Code. */
export interface GitActionButton {
  kind: GitActionKind;
  title: string;
  /** SF Symbol shown on iOS. */
  symbol: string;
  enabled: boolean;
  /** The running operation is this button's own action. */
  running: boolean;
  /** Nothing is staged yet: committing stages every change first. */
  stagesAll: boolean;
}

/** Operations (controller busy labels) that belong to each button. */
const OPERATIONS: Record<GitActionKind, readonly string[]> = {
  commit: ["commit"],
  publish: ["push"],
  sync: ["sync", "push", "pull"],
};

interface ButtonSpec {
  kind: GitActionKind;
  title: string;
  symbol: string;
  enabled: boolean;
  stagesAll?: boolean;
}

/** The commit button: Continue during a merge, staging all if nothing is. */
function commitButton(repo: GitRepo | null): ButtonSpec {
  const staged = stagedGitChanges(repo).length;
  const unstaged = bulkUnstagedGitPaths(repo).length;
  const merging = Boolean(repo?.mergeState.merging);
  const conflicted = Boolean(repo?.changes.some((c) => c.conflict !== null));
  return {
    kind: "commit",
    title: merging ? "Continue" : "Commit",
    symbol: "arrow.up",
    enabled: !conflicted && (staged + unstaged > 0 || merging),
    stagesAll: staged === 0 && unstaged > 0,
  };
}

/** Publish or sync the clean current branch; null when neither applies. */
function branchButton(repo: GitRepo): ButtonSpec | null {
  const branch = currentGitBranch(repo);
  if (!branch) return null;
  if (!branch.upstream)
    return repo.remotes.length
      ? {
          kind: "publish",
          title: "Publish Branch",
          symbol: "arrow.up",
          enabled: true,
        }
      : null;
  const { ahead, behind } = branch;
  if (!ahead && !behind) return null;
  const counts = `${behind ? ` ${String(behind)}↓` : ""}${ahead ? ` ${String(ahead)}↑` : ""}`;
  return {
    kind: "sync",
    title: `Sync Changes${counts}`,
    symbol: "arrow.up.arrow.down",
    enabled: true,
  };
}

/**
 * VS Code's SCM action button: Commit while there are changes, otherwise
 * Publish Branch (no upstream yet), otherwise Sync Changes (ahead or behind),
 * otherwise a disabled Commit. During a merge it continues the merge once no
 * conflict is left. Like VS Code's suggested smart commit, Commit includes
 * unstaged changes when nothing is staged.
 */
export function gitActionButton(
  repo: GitRepo | null,
  busyOperation: string | null,
): GitActionButton {
  const commit = commitButton(repo);
  const clean =
    repo !== null &&
    !repo.mergeState.merging &&
    stagedGitChanges(repo).length + bulkUnstagedGitPaths(repo).length === 0;
  const spec = (clean ? branchButton(repo) : null) ?? commit;
  const busy = busyOperation !== null;
  return {
    kind: spec.kind,
    title: spec.title,
    symbol: spec.symbol,
    enabled: spec.enabled && !busy,
    running: busy && OPERATIONS[spec.kind].includes(busyOperation),
    stagesAll: spec.stagesAll ?? false,
  };
}
