/**
 * Stash splicing for the git graph — port of the stash handling in
 * vscode-git-graph's `src/dataSource.ts` (`getCommits`, "Insert Stashes").
 *
 * Stashes are enumerated separately from the commit log (never via
 * `git log --all`, which would also surface the internal `index on …` /
 * `untracked files on …` parent commits as full rows). For each stash
 * entry exactly one synthetic single-parent node is spliced directly
 * above its base commit:
 *
 * - `hash`: the stash WIP commit hash
 * - `parents`: `[baseHash]` only (2nd/3rd stash parents are dropped, so
 *   no side lanes fork off to index/untracked commits)
 * - `stash`: the selector + base metadata (drives the ring node, the
 *   `stash@{n}` badge and the stash context menu)
 *
 * A stash whose base commit is not in the visible list (e.g. branch
 * filter, or not yet loaded via pagination) is skipped — like the
 * reference, which only splices when `commitLookup[baseHash]` exists.
 */

import type { GitCommit, GitStashInfo } from "./gitTypes";

/**
 * Build the synthetic single-parent row for one stash entry.
 * @internal Exported for its tests.
 */
export function stashCommitNode(stash: GitStashInfo): GitCommit {
  return {
    hash: stash.hash,
    message: stash.message,
    author: stash.author,
    email: stash.authorEmail,
    authorEmail: stash.authorEmail,
    timestamp: stash.timestamp,
    authorDate: stash.timestamp,
    committer: stash.author,
    committerEmail: stash.authorEmail,
    committerDate: stash.timestamp,
    parents: stash.baseHash ? [stash.baseHash] : [],
    body: "",
    stash: { ...stash },
  };
}

/**
 * Splice one synthetic row per stash directly above its base commit.
 * `commits` is the display-ordered base list (newest first, already
 * branch-filtered); `stashes` arrive newest first (`stash@{0}` first).
 * Stashes with an unknown/missing base are skipped. The input arrays are
 * never mutated.
 */
export function insertStashCommits(
  commits: GitCommit[],
  stashes: GitStashInfo[],
): GitCommit[] {
  if (stashes.length === 0 || commits.length === 0) return [...commits];
  const pending = stashPlacements(stashes, firstIndexByHash(commits));
  // Same base index: keep stash order (newest first); the reverse splice
  // below inserts them stacked, so sort ascending and splice from the end.
  pending.sort((a, b) => a.index - b.index);
  const out = [...commits];
  for (const item of pending.reverse()) out.splice(item.index, 0, item.node);
  return out;
}

/** Index of each commit hash's first occurrence. */
function firstIndexByHash(commits: GitCommit[]): Map<string, number> {
  const indexByHash = new Map<string, number>();
  commits.forEach((commit, index) => {
    if (!indexByHash.has(commit.hash)) indexByHash.set(commit.hash, index);
  });
  return indexByHash;
}

/** Stash nodes with the index of their base commit; unknown bases are skipped. */
function stashPlacements(
  stashes: GitStashInfo[],
  indexByHash: Map<string, number>,
): { index: number; node: GitCommit }[] {
  return stashes.flatMap((stash) => {
    const index = stash.baseHash ? indexByHash.get(stash.baseHash) : undefined;
    return index === undefined ? [] : [{ index, node: stashCommitNode(stash) }];
  });
}
