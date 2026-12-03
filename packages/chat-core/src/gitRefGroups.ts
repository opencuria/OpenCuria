/**
 * Grouping of local + remote branch ref tags, mirroring vscode-git-graph's
 * `getBranchLabels` (web/main.ts): a remote ref `origin/main` is grouped
 * with the local branch `main` when `remote.name.substring(remote.length+1)
 * === localName`. The result renders as ONE badge — local name plus one
 * italic chip per remote carrying only the remote name.
 */

import type { GitRefTag } from "./gitTypes";

/**
 * Parsed remote ref: remote name + branch name without the remote prefix.
 * @internal Exported for its tests.
 */
export interface ParsedRemoteRef {
  remote: string;
  branch: string;
}

/** One inner remote chip of a group badge. `full` is the full ref name. */
interface GitRefRemoteChip {
  full: string;
  remote: string;
}

/**
 * One rendered badge. `local` is null for remote-only badges. HEAD
 * pseudo-tags always form their own group (`isHead: true`, no remotes).
 */
export interface GitRefGroup {
  key: string;
  local: { name: string; current: boolean } | null;
  remotes: GitRefRemoteChip[];
  isHead: boolean;
}

/**
 * Split a remote ref `full` (e.g. `origin/feature/foo`) into remote +
 * branch. The longest known-remote prefix wins (protects
 * `origin/feature/foo` → `feature/foo`); otherwise the first path segment
 * is used as a fallback so unknown remotes still parse.
 * @internal Exported for its tests.
 */
export function parseRemoteRef(
  full: string,
  knownRemotes: string[],
): ParsedRemoteRef | null {
  const trimmed = full.trim();
  if (!trimmed) return null;
  const sorted = [...knownRemotes]
    .filter((r) => r.trim() !== "")
    .sort((a, b) => b.length - a.length);
  for (const remote of sorted) {
    if (trimmed === remote) return { remote, branch: "" };
    if (trimmed.startsWith(`${remote}/`)) {
      return { remote, branch: trimmed.slice(remote.length + 1) };
    }
  }
  const slash = trimmed.indexOf("/");
  if (slash <= 0 || slash === trimmed.length - 1) return null;
  return { remote: trimmed.slice(0, slash), branch: trimmed.slice(slash + 1) };
}

/**
 * Group ref tags into badges. A remote tag joins a local group only when
 * its remote is known AND the remaining branch name matches the local
 * branch name exactly (no suffix guessing — `fork/main` never matches
 * `main` unless `fork` is a known remote). Unknown / non-matching remotes
 * stay as standalone remote-only badges. HEAD pseudo-tags always stay
 * separate. The current (checked-out) branch sorts first.
 */
export function groupRefTags(
  tags: GitRefTag[],
  knownRemotes: string[],
): GitRefGroup[] {
  const heads: GitRefGroup[] = tags
    .filter((tag) => tag.name === "HEAD")
    .map((tag) => ({
      key: `head:${tag.name}`,
      local: { name: tag.name, current: true },
      remotes: [],
      isHead: true,
    }));
  const locals = localBranches(tags);
  const { grouped, standalone } = remoteChips(tags, knownRemotes, locals);
  const localGroups: GitRefGroup[] = [...locals.values()].map((local) => ({
    key: `local:${local.name}`,
    local,
    remotes: (grouped.get(local.name) ?? []).sort((a, b) =>
      a.remote.localeCompare(b.remote),
    ),
    isHead: false,
  }));
  const remoteGroups: GitRefGroup[] = standalone
    .sort((a, b) => a.full.localeCompare(b.full))
    .map((chip) => ({
      key: `remote:${chip.full}`,
      local: null,
      remotes: [chip],
      isHead: false,
    }));
  // Active branch first (vscode-git-graph prepends the checked-out label),
  // then alphabetically for stable rendering.
  return [...heads, ...[...localGroups, ...remoteGroups].sort(compareGroups)];
}

/** Local branches by name; a branch listed twice is current if either is. */
function localBranches(
  tags: GitRefTag[],
): Map<string, { name: string; current: boolean }> {
  const locals = new Map<string, { name: string; current: boolean }>();
  for (const tag of tags) {
    if (tag.name === "HEAD" || tag.remote) continue;
    const existing = locals.get(tag.name);
    if (existing) existing.current = existing.current || tag.current;
    else locals.set(tag.name, { name: tag.name, current: tag.current });
  }
  return locals;
}

/** Remote tags: chips grouped under their local branch, or standalone. */
function remoteChips(
  tags: GitRefTag[],
  knownRemotes: string[],
  locals: Map<string, unknown>,
): {
  grouped: Map<string, GitRefRemoteChip[]>;
  standalone: GitRefRemoteChip[];
} {
  const known = new Set(knownRemotes);
  const grouped = new Map<string, GitRefRemoteChip[]>();
  const standalone: GitRefRemoteChip[] = [];
  for (const tag of tags) {
    if (tag.name === "HEAD" || !tag.remote) continue;
    const parsed = parseRemoteRef(tag.name, knownRemotes);
    const branch = joinedBranch(parsed, known, locals);
    const list = branch === null ? standalone : (grouped.get(branch) ?? []);
    if (!list.some((chip) => chip.full === tag.name))
      list.push({ full: tag.name, remote: parsed?.remote ?? "" });
    if (branch !== null) grouped.set(branch, list);
  }
  return { grouped, standalone };
}

/** The local branch a remote ref joins: a known remote, the same name. */
function joinedBranch(
  parsed: { remote: string; branch: string } | null,
  known: Set<string>,
  locals: Map<string, unknown>,
): string | null {
  if (!parsed?.branch || !known.has(parsed.remote)) return null;
  return locals.has(parsed.branch) ? parsed.branch : null;
}

function compareGroups(a: GitRefGroup, b: GitRefGroup): number {
  const aCurrent = a.local?.current === true ? 0 : 1;
  const bCurrent = b.local?.current === true ? 0 : 1;
  if (aCurrent !== bCurrent) return aCurrent - bCurrent;
  return groupName(a).localeCompare(groupName(b));
}

function groupName(group: GitRefGroup): string {
  return group.local?.name ?? group.remotes[0]?.full ?? group.key;
}
