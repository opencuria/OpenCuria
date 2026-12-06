/**
 * Window virtualization of the git graph. The layout is computed for all
 * commits so branch lines stay continuous; only the visible window (plus
 * overscan) reaches the DOM: table rows, graph nodes and branch path
 * segments. Spacer rows keep the table height; the SVG overlay keeps its
 * full height and renders only visible items.
 */
import { computed, ref, type ComputedRef, type Ref } from 'vue'
import type { GitCommit } from '@opencuria/chat-core/gitTypes'
import { GIT_GRAPH_GRID_Y } from '@opencuria/chat-core/gitGraph'

const OVERSCAN_ROWS = 20
/** Assumed viewport height when no layout info exists (e.g. jsdom tests). */
const DEFAULT_VIEWPORT_HEIGHT = 480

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

export function findScrollViewport(root: HTMLElement | null): HTMLElement | null {
  if (!root) return null
  if (root.dataset['slot'] === 'scroll-area-viewport') return root
  return root.querySelector('[data-slot="scroll-area-viewport"]')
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

export function useGitGraphWindow<Node extends { hash: string }>(
  options: GitGraphWindowOptions<Node>,
) {
  const { commits, expandedIndex, expandY, vertexColours, renderedBranches, renderedNodes } =
    options
  const sectionRoot = options.root
  const HEADER_HEIGHT = options.headerHeight
  /** Scroll metrics of the ScrollArea viewport (fallback: window scroll). */
  const scrollTop = ref(0)
  const viewportHeight = ref(0)
  const scrollHost = ref<HTMLElement | null>(null)
  let scrollCleanup: (() => void) | null = null

  function readScrollMetrics(): void {
    const host = scrollHost.value
    if (host) {
      scrollTop.value = host.scrollTop
      viewportHeight.value = host.clientHeight
    } else {
      scrollTop.value = window.scrollY
      viewportHeight.value = window.innerHeight
    }
  }

  function onScroll(): void {
    readScrollMetrics()
  }

  function attachScrollTracking(): void {
    detachScrollTracking()
    readScrollMetrics()
    const root = sectionRoot.value
    const viewport = findScrollViewport(root)
    if (viewport) {
      scrollHost.value = viewport
      viewport.addEventListener('scroll', onScroll, { passive: true })
      const canObserve = typeof ResizeObserver !== 'undefined'
      const observer = canObserve
        ? new ResizeObserver(() => {
            readScrollMetrics()
          })
        : null
      observer?.observe(viewport)
      readScrollMetrics()
      scrollCleanup = () => {
        viewport.removeEventListener('scroll', onScroll)
        observer?.disconnect()
        scrollHost.value = null
      }
      return
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    scrollCleanup = () => {
      window.removeEventListener('scroll', onScroll)
    }
  }

  function detachScrollTracking(): void {
    scrollCleanup?.()
    scrollCleanup = null
  }

  function rowHeightAt(index: number): number {
    return index === expandedIndex.value && expandedIndex.value > -1
      ? GIT_GRAPH_GRID_Y + expandY.value
      : GIT_GRAPH_GRID_Y
  }

  /** Cumulative offset (px) of the top of row `index`. */
  function rowOffsetTop(index: number): number {
    const expanded = expandedIndex.value
    const extra = expanded > -1 && index > expanded ? expandY.value : 0
    return index * GIT_GRAPH_GRID_Y + extra
  }

  /** Inclusive visible window [start, end] over commit indices. */
  const visibleRange = computed(() => {
    const total = commits.value.length
    if (total === 0) return { start: 0, end: -1 }
    // jsdom reports clientHeight 0 (no layout) — assume a typical viewport so
    // long histories still virtualize instead of rendering everything.
    const height = viewportHeight.value > 0 ? viewportHeight.value : DEFAULT_VIEWPORT_HEIGHT
    const top = Math.max(0, scrollTop.value - HEADER_HEIGHT)
    const bottom = top + height
    // Binary search: first index whose row bottom exceeds `top`.
    let lo = 0
    let hi = total - 1
    let first = 0
    while (lo <= hi) {
      const mid = (lo + hi) >> 1
      if (rowOffsetTop(mid) + rowHeightAt(mid) > top) {
        first = mid
        hi = mid - 1
      } else {
        lo = mid + 1
      }
    }
    let last = first
    while (last + 1 < total && rowOffsetTop(last + 1) < bottom) last++
    return {
      start: Math.max(0, first - OVERSCAN_ROWS),
      end: Math.min(total - 1, last + OVERSCAN_ROWS),
    }
  })

  const topSpacerHeight = computed(() => rowOffsetTop(visibleRange.value.start))
  const bottomSpacerHeight = computed(() => {
    const total = commits.value.length
    const { end } = visibleRange.value
    if (total === 0 || end < 0) return 0
    const totalHeight = rowOffsetTop(total - 1) + rowHeightAt(total - 1)
    return Math.max(0, totalHeight - (rowOffsetTop(end) + rowHeightAt(end)))
  })

  const visibleRows = computed<VisibleRow[]>(() => {
    const { start, end } = visibleRange.value
    if (end < start) return []
    const rows: VisibleRow[] = []
    for (let i = start; i <= end; i++) {
      const commit = commits.value[i]
      if (!commit) continue
      rows.push({ commit, index: i, colour: vertexColours.value[i] ?? 0 })
    }
    return rows
  })

  // --- SVG overlay: DOM only renders the visible window -------------------------
  // Branch path segments are filtered by the row span they cover (parsed from
  // the path's y-extent, incl. expandY shift); nodes are filtered by hash set
  // (layout order may differ from display order after child-before-parent
  // reorder, so index-based filtering would be wrong).

  const visibleNodeHashes = computed(() => {
    const { start, end } = visibleRange.value
    const set = new Set<string>()
    for (let i = start; i <= end; i++) {
      const hash = commits.value[i]?.hash
      if (hash) set.add(hash)
    }
    return set
  })

  const visibleBranches = computed<VisibleBranchPath[]>(() => {
    const { start, end } = visibleRange.value
    if (end < start) return []
    const top = rowOffsetTop(start) - OVERSCAN_ROWS * GIT_GRAPH_GRID_Y
    const bottom = rowOffsetTop(end) + rowHeightAt(end) + OVERSCAN_ROWS * GIT_GRAPH_GRID_Y
    const out: VisibleBranchPath[] = []
    renderedBranches.value.forEach((branch, branchIndex) => {
      if (!branch.d) return
      const range = pathYRange(branch.d)
      // No parseable extent → keep (safe fallback, never drop lines).
      if (!range || (range.max >= top && range.min <= bottom)) {
        out.push({ key: `branch-${String(branchIndex)}`, d: branch.d, colour: branch.colour })
      }
    })
    return out
  })

  const visibleNodes = computed(() =>
    renderedNodes.value.filter((node) => visibleNodeHashes.value.has(node.hash)),
  )

  return {
    scrollHost,
    readScrollMetrics,
    attachScrollTracking,
    detachScrollTracking,
    topSpacerHeight,
    bottomSpacerHeight,
    visibleRows,
    visibleBranches,
    visibleNodes,
  }
}
