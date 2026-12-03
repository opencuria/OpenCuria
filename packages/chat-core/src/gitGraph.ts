/**
 * Git graph layout engine — pure TypeScript port of the layout geometry in
 * vscode-git-graph's `web/graph.ts` (Branch/Vertex/Graph classes), without
 * any DOM/SVG rendering.
 *
 * Shared by the web and mobile Git graphs: each client converts the returned
 * vertices/branches to SVG pixels via `vertexPixel` / `branchPath`.
 */

import { GraphLayoutEngine, type GraphSegment } from "./gitGraphEngine";
import type { GitCommit } from "./gitTypes";
import { lastItem } from "./lists";

// --- Constants (defaults from vscode-git-graph `src/config.ts`) ---

/** Horizontal grid step in px. */
const GIT_GRAPH_GRID_X = 16;
/** Vertical grid step in px. */
export const GIT_GRAPH_GRID_Y = 24;
/** Horizontal graph offset in px. */
const GIT_GRAPH_OFFSET_X = 16;
/** Vertical graph offset in px. */
const GIT_GRAPH_OFFSET_Y = 12;
/** Commit node radius in px. */
export const GIT_GRAPH_NODE_R = 4;
/** Extra vertical space in px when a commit row is expanded. */
const GIT_GRAPH_EXPAND_Y = 250;
/** Number of branch lane colours; each client maps indexes to its palette. */
export const GIT_GRAPH_COLOR_COUNT = 8;
/** Bezier control offset factor for the rounded graph style. */
export const GIT_GRAPH_CURVE_FACTOR_ROUNDED = 0.8;
/** Curve offset `d` for the rounded style (GRID_Y * 0.8 = 19.2). */
const GIT_GRAPH_CURVE_D = GIT_GRAPH_GRID_Y * GIT_GRAPH_CURVE_FACTOR_ROUNDED;

// --- Public types ---

/** A rendered branch: colour index plus its logical segments. */
export interface GraphBranch {
  colour: number;
  segments: GraphSegment[];
}

/** A placed commit vertex. */
export interface GraphVertex {
  id: number;
  hash: string;
  /** Placed column. */
  x: number;
  /** Next free column at this row (drives width computation). */
  nextX: number;
  /** Raw branch colour index (resolve via `colour % GIT_GRAPH_COLOR_COUNT`). */
  colour: number;
  isCurrent: boolean;
  isMerge: boolean;
}

/** Full engine layout for a commit list. */
export interface GitGraphLayout {
  vertices: GraphVertex[];
  branches: GraphBranch[];
  /** Per-vertex colour index (already modulo the palette length). */
  vertexColours: number[];
  contentWidth: number;
  height: number;
}

export interface ComputeGitGraphLayoutOptions {
  headHash?: string | null;
  expandedIndex?: number;
  expandY?: number;
}

// --- Layout computation (port of `Graph.loadCommits`) ---

/** Index of the earliest listed parent of a commit, or -1. */
function earliestParentIndex(
  commit: GitCommit,
  position: ReadonlyMap<string, number>,
): number {
  const indexes = commit.parents.flatMap((parent) => {
    const index = position.get(parent);
    return index === undefined ? [] : [index];
  });
  return indexes.length ? Math.min(...indexes) : -1;
}

/**
 * Stable reorder that guarantees child-before-parent order without
 * re-sorting by timestamp: repeatedly move a commit directly before its
 * earliest parent when it appears after one. Already-ordered lists are
 * returned unchanged (same element order).
 */
function enforceChildBeforeParent(commits: GitCommit[]): GitCommit[] {
  const ordered = [...commits];
  const position = new Map<string, number>();
  const reindex = (): void => {
    position.clear();
    ordered.forEach((commit, index) => position.set(commit.hash, index));
  };
  /** Move the first commit listed after its parent; false when none is. */
  const moveOne = (): boolean => {
    for (const [i, commit] of ordered.entries()) {
      const earliestParent = earliestParentIndex(commit, position);
      if (earliestParent !== -1 && earliestParent < i) {
        ordered.splice(earliestParent, 0, ...ordered.splice(i, 1));
        reindex();
        return true;
      }
    }
    return false;
  };
  reindex();
  let guard = ordered.length * ordered.length + 1;
  while (guard-- > 0 && moveOne());
  return ordered;
}

/**
 * Compute the Git Graph layout for commits in given order (newest first).
 *
 * The input order is authoritative and is never re-sorted — like the
 * reference, which relies on the order delivered by the data source.
 * Ordering guarantee: every commit must appear before its parents (child-
 * before-parent, i.e. newest first). Entries violating this (e.g. a test or
 * mock listing a commit after its parent) are moved directly before their
 * first missing parent, so the ported determinePath pass can still form
 * one continuous branch (mirrors the reference behaviour where parents
 * already sit later in the list).
 */
export function computeGitGraphLayout(
  inputCommits: GitCommit[],
  opts: ComputeGitGraphLayoutOptions = {},
): GitGraphLayout {
  const {
    headHash = null,
    expandedIndex = -1,
    expandY = GIT_GRAPH_EXPAND_Y,
  } = opts;

  // Enforce child-before-parent order: the determinePath port (like the
  // reference) expects every parent to sit later in the list. Bubble any
  // commit directly before its earliest parent when violated.
  const commits = enforceChildBeforeParent(inputCommits);
  if (commits.length === 0) {
    return {
      vertices: [],
      branches: [],
      vertexColours: [],
      contentWidth: getContentWidth([]),
      height: getGraphHeight(0, false, expandY),
    };
  }
  const engine = new GraphLayoutEngine(commits, headHash);
  engine.run();

  const exportedVertices: GraphVertex[] = commits.map((commit, index) => {
    const v = engine.vertex(index);
    return {
      id: v.id,
      hash: commit.hash,
      x: v.getPoint().x,
      nextX: v.getNextX(),
      colour: v.getColour(),
      isCurrent: v.getIsCurrent(),
      isMerge: v.isMerge(),
    };
  });

  const exportedBranches: GraphBranch[] = engine.branches.map((b) => ({
    colour: b.getColour(),
    segments: b.getLines().map((line) => ({
      p1: { ...line.p1 },
      p2: { ...line.p2 },
      lockedFirst: line.lockedFirst,
    })),
  }));

  const expanded = expandedIndex > -1;
  return {
    vertices: exportedVertices,
    branches: exportedBranches,
    vertexColours: exportedVertices.map(
      (v) => v.colour % GIT_GRAPH_COLOR_COUNT,
    ),
    contentWidth: getContentWidth(exportedVertices),
    height: getGraphHeight(commits.length, expanded, expandY),
  };
}

// --- Pixel helpers (pure, no DOM) ---

/** Pixel centre of a vertex, stretching rows below an expanded commit. */
export function vertexPixel(
  vertex: Pick<GraphVertex, "id" | "x">,
  expandedIndex = -1,
  expandY: number = GIT_GRAPH_EXPAND_Y,
): { cx: number; cy: number } {
  return {
    cx: vertex.x * GIT_GRAPH_GRID_X + GIT_GRAPH_OFFSET_X,
    cy:
      vertex.id * GIT_GRAPH_GRID_Y +
      GIT_GRAPH_OFFSET_Y +
      (expandedIndex > -1 && vertex.id > expandedIndex ? expandY : 0),
  };
}

interface PlacedPixelLine {
  p1: { x: number; y: number };
  p2: { x: number; y: number };
}

/** Pixel coordinates of one logical point. */
function pixelPoint(point: { x: number; y: number }): { x: number; y: number } {
  return {
    x: point.x * GIT_GRAPH_GRID_X + GIT_GRAPH_OFFSET_X,
    y: point.y * GIT_GRAPH_GRID_Y + GIT_GRAPH_OFFSET_Y,
  };
}

/**
 * The pixel lines of one segment. If a commit is expanded, the graph
 * stretches for the commit details view height.
 */
function placeSegment(
  line: GraphSegment,
  expandAt: number,
  expandY: number,
): PlacedPixelLine[] {
  const p1 = pixelPoint(line.p1);
  const p2 = pixelPoint(line.p2);
  const expanded = expandAt > -1;
  if (!expanded) return [{ p1, p2 }];
  if (line.p1.y > expandAt) {
    // The line starts after the expansion, move the whole line lower
    return [
      {
        p1: { x: p1.x, y: p1.y + expandY },
        p2: { x: p2.x, y: p2.y + expandY },
      },
    ];
  }
  if (line.p2.y <= expandAt) return [{ p1, p2 }];
  // The line crosses the expansion
  if (p1.x === p2.x) {
    // The line is vertical, extend the endpoint past the expansion
    return [{ p1, p2: { x: p2.x, y: p2.y + expandY } }];
  }
  if (line.lockedFirst) {
    // Locked to the first point, the transition stays in its normal position
    return [
      { p1, p2 },
      {
        p1: { x: p2.x, y: p1.y + GIT_GRAPH_GRID_Y },
        p2: { x: p2.x, y: p2.y + expandY },
      },
    ];
  }
  // Locked to the second point, the transition moves to after the expansion
  return [
    { p1, p2: { x: p1.x, y: p2.y - GIT_GRAPH_GRID_Y + expandY } },
    { p1: { x: p1.x, y: p1.y + expandY }, p2: { x: p2.x, y: p2.y + expandY } },
  ];
}

function isVertical(line: PlacedPixelLine): boolean {
  return line.p1.x === line.p2.x;
}

/** Join consecutive straight vertical lines by removing the 'middle' point. */
function joinStraightRuns(lines: PlacedPixelLine[]): PlacedPixelLine[] {
  const joined: PlacedPixelLine[] = [];
  for (const line of lines) {
    const previous = lastItem(joined);
    if (
      previous &&
      isVertical(previous) &&
      isVertical(line) &&
      previous.p2.x === line.p1.x &&
      previous.p2.y === line.p1.y
    ) {
      previous.p2.y = line.p2.y;
    } else {
      joined.push(line);
    }
  }
  return joined;
}

/** One line of the SVG path: straight when vertical, else a bezier curve. */
function pathStep(line: PlacedPixelLine): string {
  const { x: x1, y: y1 } = line.p1;
  const { x: x2, y: y2 } = line.p2;
  if (x1 === x2) return `L${x2.toFixed(0)},${y2.toFixed(1)}`;
  const d = GIT_GRAPH_CURVE_D;
  return `C${x1.toFixed(0)},${(y1 + d).toFixed(1)} ${x2.toFixed(0)},${(y2 - d).toFixed(1)} ${x2.toFixed(0)},${y2.toFixed(1)}`;
}

/**
 * Convert a commit branch into its rounded SVG path (port of `Branch.draw`).
 * Disconnected segments start a new subpath within the same SVG path.
 */
export function branchPath(
  branch: GraphBranch,
  expandedIndex = -1,
  expandY: number = GIT_GRAPH_EXPAND_Y,
): string {
  const lines = joinStraightRuns(
    branch.segments.flatMap((line) =>
      placeSegment(line, expandedIndex, expandY),
    ),
  );
  let path = "";
  let previous: PlacedPixelLine | null = null;
  for (const line of lines) {
    const { x, y } = line.p1;
    // If the path hasn't been started or the new point belongs to a different path, move to p1
    if (
      path === "" ||
      (previous && (x !== previous.p2.x || y !== previous.p2.y))
    )
      path += `M${x.toFixed(0)},${y.toFixed(1)}`;
    path += pathStep(line);
    previous = line;
  }
  return path;
}

/** Total graph height in px (port of `Graph.getHeight`). */
function getGraphHeight(
  count: number,
  expanded: boolean,
  expandY: number = GIT_GRAPH_EXPAND_Y,
): number {
  return (
    count * GIT_GRAPH_GRID_Y +
    GIT_GRAPH_OFFSET_Y -
    GIT_GRAPH_GRID_Y / 2 +
    (expanded ? expandY : 0)
  );
}

/** Graph content width in px (port of `Graph.getContentWidth`). */
function getContentWidth(vertices: Pick<GraphVertex, "nextX">[]): number {
  let x = 0;
  for (const v of vertices) {
    if (v.nextX > x) x = v.nextX;
  }
  return 2 * GIT_GRAPH_OFFSET_X + (x - 1) * GIT_GRAPH_GRID_X;
}

/**
 * Return only the commits reachable from the given tip hash (used by the
 * graph's branch filter).
 */
export function filterReachableCommits(
  commits: GitCommit[],
  tipHash: string,
): GitCommit[] {
  const byHash = new Map(commits.map((c) => [c.hash, c]));
  const reachable = new Set<string>();
  const stack = [tipHash];
  for (let hash = stack.pop(); hash !== undefined; hash = stack.pop()) {
    if (reachable.has(hash)) continue;
    const commit = byHash.get(hash);
    if (!commit) continue;
    reachable.add(hash);
    stack.push(...commit.parents);
  }
  return commits.filter((c) => reachable.has(c.hash));
}
