import { useMemo } from "react";
import {
  computeGitGraphLayout,
  filterReachableCommits,
} from "@opencuria/chat-core/gitGraph";
import { gitRefTagsByHash } from "@opencuria/chat-core/gitModel";
import {
  groupRefTags,
  type GitRefGroup,
} from "@opencuria/chat-core/gitRefGroups";
import { insertStashCommits } from "@opencuria/chat-core/gitStash";
import type {
  GitCommit,
  GitFileChange,
  GitRepo,
} from "@opencuria/chat-core/gitTypes";
import {
  buildGraphRows,
  graphColumnWidth,
  graphLaneCount,
  type GraphGeometry,
  type GraphRow,
} from "./graphRows";
import {
  GRAPH_GRID_X,
  GRAPH_MAX_WIDTH,
  GRAPH_MIN_GRID_X,
  GRAPH_OFFSET_X,
  ROW_HEIGHT,
} from "./GitRows";

type Side = "staged" | "unstaged";

/** One row of the Git panel's list. */
export type GitListItem =
  | { type: "changes-group"; key: string; side: Side }
  | { type: "change"; key: string; side: Side; change: GitFileChange }
  | { type: "empty"; key: string; text: string }
  | { type: "graph-header"; key: string }
  | { type: "commit"; key: string; commit: GitCommit; index: number }
  | { type: "graph-empty"; key: string; text: string };

/** A collapsible list of changes. */
interface ChangeGroup {
  side: Side;
  open: boolean;
  changes: GitFileChange[];
}

type BySide<T> = Record<Side, T>;

const GROUP_TEXT: Record<Side, { key: string; empty: string; prefix: string }> =
  {
    staged: { key: "staged", empty: "No staged changes", prefix: "s" },
    unstaged: { key: "changes", empty: "No changes", prefix: "u" },
  };

function groupItems({ side, open, changes }: ChangeGroup): GitListItem[] {
  const text = GROUP_TEXT[side];
  const header: GitListItem = {
    type: "changes-group",
    key: `group-${text.key}`,
    side,
  };
  if (!open) return [header];
  const rows = changes.map(
    (change): GitListItem => ({
      type: "change",
      key: `${text.prefix}:${change.path}`,
      side,
      change,
    }),
  );
  const empty: GitListItem[] = changes.length
    ? []
    : [{ type: "empty", key: `empty-${text.key}`, text: text.empty }];
  return [header, ...rows, ...empty];
}

function graphItems(commits: GitCommit[], isUnborn: boolean): GitListItem[] {
  const empty: GitListItem[] = commits.length
    ? []
    : [
        {
          type: "graph-empty",
          key: "graph-empty",
          text: isUnborn
            ? "No commits yet — commit something to start the history"
            : "No commits to show",
        },
      ];
  return [
    { type: "graph-header", key: "graph-header" },
    ...empty,
    ...commits.map(
      (commit, index): GitListItem => ({
        type: "commit",
        key: `c:${commit.hash}`,
        commit,
        index,
      }),
    ),
  ];
}

/** Staged changes, changes, then the commit graph. */
export function gitListItems(input: {
  changes: BySide<GitFileChange[]>;
  open: BySide<boolean>;
  commits: GitCommit[];
  isUnborn: boolean;
}): GitListItem[] {
  const { changes, open } = input;
  return [
    ...groupItems({
      side: "staged",
      open: open.staged,
      changes: changes.staged,
    }),
    ...groupItems({
      side: "unstaged",
      open: open.unstaged,
      changes: changes.unstaged,
    }),
    ...graphItems(input.commits, input.isUnborn),
  ];
}

/** Commits of the history, of one branch when filtered, with stashes. */
function visibleCommits(repo: GitRepo, branch: string | null): GitCommit[] {
  const tip = branch
    ? repo.branches.find((b) => b.name === branch)?.tipHash
    : undefined;
  const base = tip ? filterReachableCommits(repo.commits, tip) : repo.commits;
  return insertStashCommits(base, repo.stashes);
}

/** Lane spacing that fits the lanes into the graph column. */
function graphGeometry(lanes: number): GraphGeometry {
  const gridX = Math.max(
    GRAPH_MIN_GRID_X,
    Math.min(
      GRAPH_GRID_X,
      (GRAPH_MAX_WIDTH - 2 * GRAPH_OFFSET_X) / Math.max(1, lanes - 1),
    ),
  );
  return { rowHeight: ROW_HEIGHT, gridX, offsetX: GRAPH_OFFSET_X };
}

export interface GitGraph {
  /** The branch filter, once the branch exists. */
  activeFilter: string | null;
  commits: GitCommit[];
  rows: GraphRow[];
  width: number;
  /** Branch and remote badges by commit hash. */
  refGroups: Map<string, GitRefGroup[]>;
}

/** The commit graph of the selected repository. */
export function useGitGraph(
  repo: GitRepo | null,
  filter: string | null,
): GitGraph {
  const activeFilter = repo?.branches.some((b) => b.name === filter)
    ? filter
    : null;
  const commits = useMemo(
    () => (repo ? visibleCommits(repo, activeFilter) : []),
    [activeFilter, repo],
  );
  const headHash = repo?.headHash ?? null;
  const { rows, width } = useMemo(() => {
    const layout = computeGitGraphLayout(commits, { headHash });
    const lanes = graphLaneCount(layout);
    const geometry = graphGeometry(lanes);
    return {
      rows: buildGraphRows(layout, geometry),
      width: Math.min(GRAPH_MAX_WIDTH, graphColumnWidth(lanes, geometry)),
    };
  }, [commits, headHash]);
  const refGroups = useMemo(() => {
    const map = new Map<string, GitRefGroup[]>();
    for (const [hash, tags] of gitRefTagsByHash(repo))
      map.set(hash, groupRefTags(tags, repo?.remotes ?? []));
    return map;
  }, [repo]);
  return { activeFilter, commits, rows, width, refGroups };
}

const DETACHED_HEAD: GitRefGroup = {
  key: "head:HEAD",
  local: { name: "HEAD", current: true },
  remotes: [],
  isHead: true,
};

/** A commit's badges; a detached HEAD gets its own badge first. */
export function commitBadges(
  graph: GitGraph,
  commit: GitCommit,
  detachedHead: string | null,
): GitRefGroup[] {
  const groups = graph.refGroups.get(commit.hash) ?? [];
  return commit.hash === detachedHead ? [DETACHED_HEAD, ...groups] : groups;
}
