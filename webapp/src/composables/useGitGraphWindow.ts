/**
 * Window virtualization of the git graph. The layout is computed for all
 * commits so branch lines stay continuous; only the visible window (plus
 * overscan) reaches the DOM: table rows, graph nodes and branch path
 * segments. Spacer rows keep the table height; the SVG overlay keeps its
 * full height and renders only visible items.
 */
import { computed, type ComputedRef, type Ref } from 'vue'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'
import { GIT_GRAPH_GRID_Y } from '@opencuria/chat-core/gitGraph'
import { useScrollViewport } from './useScrollViewport'

const OVERSCAN_ROWS = 20

export interface GitGraphWindowOptions<Node extends { hash: string }> {
  commits: ComputedRef<GitCommit[]>
  expandedIndex: ComputedRef<number>
  expandY: ComputedRef<number>
  vertexColours: ComputedRef<number[]>
  renderedBranches: ComputedRef<{ colour: number; d: string }[]>
  renderedNodes: ComputedRef<Node[]>
  /** Section root that contains the ScrollArea viewport. */
  root: Ref<HTMLElement | null>
  /** Fixed table header height in px; the graph SVG starts below it. */
  headerHeight: number
}

/** Inclusive row indices [start, end]; end < start when empty. */
interface RowWindow {
  start: number
  end: number
}

interface VisibleRow {
  commit: GitCommit
  index: number
  colour: number
}

interface VisibleBranchPath {
  key: string
  d: string
  colour: number
}

/** Parse an SVG path's y-extent (min/max) to decide window visibility. */
function pathYRange(d: string): { min: number; max: number } | null {
  const matches = d.match(/-?\d+(?:\.\d+)?/g)
  if (!matches || matches.length < 4) return null
  let min = Number.POSITIVE_INFINITY
  let max = Number.NEGATIVE_INFINITY
  // Path commands alternate x,y pairs.
  for (let i = 1; i < matches.length; i += 2) {
    const y = Number(matches[i])
    if (Number.isNaN(y)) continue
    if (y < min) min = y
    if (y > max) max = y
  }
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null
  return { min, max }
}

/** Row heights and offsets; only the expanded row is taller. */
interface RowGeometry {
  rowHeightAt: (index: number) => number
  /** Cumulative offset (px) of the top of row `index`. */
  rowOffsetTop: (index: number) => number
}

function rowGeometry(expandedIndex: Ref<number>, expandY: Ref<number>): RowGeometry {
  return {
    rowHeightAt: (index) =>
      index === expandedIndex.value && expandedIndex.value > -1
        ? GIT_GRAPH_GRID_Y + expandY.value
        : GIT_GRAPH_GRID_Y,
    rowOffsetTop: (index) => {
      const expanded = expandedIndex.value
      const extra = expanded > -1 && index > expanded ? expandY.value : 0
      return index * GIT_GRAPH_GRID_Y + extra
    },
  }
}

/** Binary search: the first row whose bottom lies below `top`. */
function firstRowBelow(total: number, top: number, geometry: RowGeometry): number {
  let lo = 0
  let hi = total - 1
  let first = 0
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (geometry.rowOffsetTop(mid) + geometry.rowHeightAt(mid) > top) {
      first = mid
      hi = mid - 1
    } else {
      lo = mid + 1
    }
  }
  return first
}

/** A drawable branch path with its y-extent (null: unknown, always drawn). */
interface BranchPath extends VisibleBranchPath {
  extent: { min: number; max: number } | null
}

/** Branch paths with their y-extent, parsed once per layout instead of per scroll. */
function branchPaths(branches: { colour: number; d: string }[]): BranchPath[] {
  const out: BranchPath[] = []
  branches.forEach((branch, branchIndex) => {
    if (!branch.d) return
    out.push({
      key: `branch-${String(branchIndex)}`,
      d: branch.d,
      colour: branch.colour,
      extent: pathYRange(branch.d),
    })
  })
  return out
}

/** Branch path segments whose y-extent meets the rendered rows (plus overscan). */
function branchesInWindow(
  branches: BranchPath[],
  range: { start: number; end: number },
  geometry: RowGeometry,
): VisibleBranchPath[] {
  const { start, end } = range
  if (end < start) return []
  const top = geometry.rowOffsetTop(start) - OVERSCAN_ROWS * GIT_GRAPH_GRID_Y
  const bottom =
    geometry.rowOffsetTop(end) + geometry.rowHeightAt(end) + OVERSCAN_ROWS * GIT_GRAPH_GRID_Y
  // No parseable extent → keep (safe fallback, never drop lines).
  return branches.filter(({ extent }) => !extent || (extent.max >= top && extent.min <= bottom))
}

export function useGitGraphWindow<Node extends { hash: string }>(
  options: GitGraphWindowOptions<Node>,
) {
  const { commits, vertexColours, renderedBranches, renderedNodes } = options
  const scroll = useScrollViewport(options.root)
  const geometry = rowGeometry(options.expandedIndex, options.expandY)
  const { rowHeightAt, rowOffsetTop } = geometry

  /**
   * Inclusive visible window [start, end] over commit indices. Scrolling
   * within the same rows keeps the previous object, so nothing re-renders.
   */
  const visibleRange = computed<RowWindow>((previous) => {
    const next = windowAt(commits.value.length)
    return previous?.start === next.start && previous.end === next.end ? previous : next
  })

  function windowAt(total: number): RowWindow {
    if (total === 0) return { start: 0, end: -1 }
    const top = Math.max(0, scroll.scrollTop.value - options.headerHeight)
    const bottom = top + scroll.visibleHeight()
    const first = firstRowBelow(total, top, geometry)
    let last = first
    while (last + 1 < total && rowOffsetTop(last + 1) < bottom) last++
    return {
      start: Math.max(0, first - OVERSCAN_ROWS),
      end: Math.min(total - 1, last + OVERSCAN_ROWS),
    }
  }

  const bottomSpacerHeight = computed(() => {
    const total = commits.value.length
    const { end } = visibleRange.value
    if (total === 0 || end < 0) return 0
    const totalHeight = rowOffsetTop(total - 1) + rowHeightAt(total - 1)
    return Math.max(0, totalHeight - (rowOffsetTop(end) + rowHeightAt(end)))
  })

  const visibleRows = computed<VisibleRow[]>(() => {
    const { start, end } = visibleRange.value
    const rows: VisibleRow[] = []
    for (let i = start; i <= end; i++) {
      const commit = commits.value[i]
      if (commit) rows.push({ commit, index: i, colour: vertexColours.value[i] ?? 0 })
    }
    return rows
  })

  // --- SVG overlay: DOM only renders the visible window -------------------------
  // Branch path segments are filtered by the row span they cover (parsed from
  // the path's y-extent, incl. expandY shift); nodes are looked up by hash
  // (layout order may differ from display order after child-before-parent
  // reorder, so index-based filtering would be wrong).
  const paths = computed(() => branchPaths(renderedBranches.value))
  const nodesByHash = computed(() => new Map(renderedNodes.value.map((node) => [node.hash, node])))

  return {
    scrollHost: scroll.scrollHost,
    readScrollMetrics: scroll.readScrollMetrics,
    attachScrollTracking: scroll.attachScrollTracking,
    detachScrollTracking: scroll.detachScrollTracking,
    topSpacerHeight: computed(() => rowOffsetTop(visibleRange.value.start)),
    bottomSpacerHeight,
    visibleRows,
    visibleBranches: computed(() => branchesInWindow(paths.value, visibleRange.value, geometry)),
    visibleNodes: computed(() =>
      visibleRows.value.flatMap(({ commit }) => nodesByHash.value.get(commit.hash) ?? []),
    ),
  }
}
