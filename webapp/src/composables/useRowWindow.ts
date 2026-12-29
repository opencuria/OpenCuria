/**
 * Window virtualization of equally tall rows in a ScrollArea: only the rows
 * in view (plus overscan) reach the DOM and spacers keep the scroll height.
 * Scrolling within the same rows keeps the window, so nothing re-renders.
 */
import { computed, type Ref } from 'vue'
import { useScrollViewport } from './useScrollViewport'

const OVERSCAN_ROWS = 10

export interface RowWindowOptions {
  count: Ref<number>
  /** Height of every row in px. */
  rowHeight: number
  /** Section root that contains the ScrollArea viewport. */
  root: Ref<HTMLElement | null>
  /** Height in px of the content above the first row (e.g. padding). */
  offset?: number
}

/** Rows [start, end) to render. */
interface RowRange {
  start: number
  end: number
}

export function useRowWindow(options: RowWindowOptions) {
  const { rowHeight } = options
  const scroll = useScrollViewport(options.root)

  const range = computed<RowRange>((previous) => {
    const count = options.count.value
    const top = Math.max(0, scroll.scrollTop.value - (options.offset ?? 0))
    const first = Math.floor(top / rowHeight)
    const shown = Math.ceil(scroll.visibleHeight() / rowHeight) + 1
    const start = Math.min(count, Math.max(0, first - OVERSCAN_ROWS))
    const end = Math.min(count, first + shown + OVERSCAN_ROWS)
    return previous?.start === start && previous.end === end ? previous : { start, end }
  })

  return {
    range,
    topSpacerHeight: computed(() => range.value.start * rowHeight),
    bottomSpacerHeight: computed(() =>
      Math.max(0, (options.count.value - range.value.end) * rowHeight),
    ),
    attachScrollTracking: scroll.attachScrollTracking,
    detachScrollTracking: scroll.detachScrollTracking,
  }
}
