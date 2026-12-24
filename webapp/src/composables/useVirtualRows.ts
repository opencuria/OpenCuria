import { ref, shallowRef } from 'vue'
import type { Ref } from 'vue'

interface VirtualRowsOptions {
  /** Height assumed for a row that was not measured yet. */
  estimate: number
  /** Gap between two rows. */
  gap: number
}

interface RowRange {
  start: number
  end: number
}

/** A rendered row (by index) or a spacer standing in for hidden rows. */
type RowSegment = { kind: 'row'; index: number } | { kind: 'gap'; id: string; height: number }

const TAIL_ROWS = 20
const MAX_RANGE_ROWS = 40
const MAX_PINNED_ROWS = 1000

/**
 * Virtual list model: measured row heights by key with prefix sums, the
 * rendered range and pinned rows, and the spacers between rendered rows.
 * Heights include the gaps between hidden rows, so spacers keep the
 * scroll height exact.
 */
class VirtualRows {
  /** Rows [start, end) that are rendered. */
  readonly range: Ref<RowRange> = ref({ start: 0, end: 0 })
  /** Keys of rows that stay rendered outside the range (e.g. focused rows). */
  readonly pinned: Ref<Set<string>> = ref(new Set<string>())
  private readonly heights = new Map<string, number>()
  private keys: string[] = []
  private indexes = new Map<string, number>()
  // prefix[i] is the height of rows [0, i); a new array per rebuild
  // re-renders whatever reads it.
  private readonly prefix = shallowRef<number[]>([0])

  constructor(private readonly options: VirtualRowsOptions) {}

  /** Re-index after the rows changed; false when the keys are the same. */
  sync(nextKeys: string[]): boolean {
    const keys = this.keys
    if (nextKeys.length === keys.length && nextKeys.every((key, index) => key === keys[index])) {
      return false
    }
    const current = new Set(nextKeys)
    for (const key of this.heights.keys()) {
      if (!current.has(key)) this.heights.delete(key)
    }
    this.keys = nextKeys
    this.indexes = new Map(nextKeys.map((key, index) => [key, index]))
    const length = nextKeys.length
    // Rows added in front move the range along: the same rows stay rendered.
    const added = this.indexes.get(keys[0] ?? '') ?? 0
    const start = Math.min(added + this.range.value.start, Math.max(0, length - TAIL_ROWS))
    const end = Math.min(
      length,
      Math.max(start, Math.min(added + this.range.value.end, start + MAX_RANGE_ROWS)),
    )
    this.setRange({ start, end })
    const livePins = new Set([...this.pinned.value].filter((key) => this.indexes.has(key)))
    if (livePins.size !== this.pinned.value.size) this.pinned.value = livePins
    this.rebuild()
    return true
  }

  hasRow(key: string): boolean {
    return this.indexes.has(key)
  }

  knownHeight(key: string): number {
    return this.heights.get(key) ?? this.options.estimate
  }

  setHeights(measured: Map<string, number>): void {
    for (const [key, height] of measured) this.heights.set(key, height)
    this.rebuild()
  }

  /** Forget all measurements and pins (another list is shown). */
  reset(): void {
    this.heights.clear()
    this.rebuild()
    this.pinned.value = new Set()
  }

  setRange({ start, end }: RowRange): void {
    if (this.range.value.start !== start || this.range.value.end !== end) {
      this.range.value = { start, end }
    }
  }

  /** Render the last rows of the list. */
  showTail(): void {
    const length = this.keys.length
    this.range.value = { start: Math.max(0, length - TAIL_ROWS), end: length }
  }

  /** The range covering the viewport [top, bottom) plus overscan. */
  rangeFor(top: number, bottom: number): RowRange {
    const length = this.keys.length
    const firstVisible = this.firstRowEndingAtOrAfter(top)
    let start = Math.max(0, Math.min(firstVisible, length) - 5)
    const visibleEnd = this.firstRowEndingAtOrAfter(bottom)
    let end = visibleEnd >= length ? length : Math.min(length, visibleEnd + 6)
    if (end - start > MAX_RANGE_ROWS) {
      start = Math.max(0, Math.min(start, firstVisible - 5))
      end = Math.min(length, start + MAX_RANGE_ROWS)
    }
    return { start, end }
  }

  segments(): RowSegment[] {
    const result: RowSegment[] = []
    let nextHidden = 0
    for (const index of this.renderedIndexes()) {
      if (nextHidden < index) {
        const id = `gap-${String(nextHidden)}-${String(index)}`
        result.push({ kind: 'gap', id, height: this.hiddenHeight(nextHidden, index) })
      }
      result.push({ kind: 'row', index })
      nextHidden = index + 1
    }
    const length = this.keys.length
    if (nextHidden < length) {
      const id = `gap-${String(nextHidden)}-end`
      result.push({ kind: 'gap', id, height: this.hiddenHeight(nextHidden, length) })
    }
    return result
  }

  pin(key: string, isPinned: boolean): void {
    const next = new Set(this.pinned.value)
    if (isPinned) next.add(key)
    else next.delete(key)
    this.pinned.value = next
  }

  private prefixAt(index: number): number {
    return this.prefix.value[index] ?? 0
  }

  private rebuild(): void {
    const { estimate, gap } = this.options
    const next: number[] = [0]
    this.keys.forEach((key, index) => {
      const before = next[index] ?? 0
      next.push(before + (this.heights.get(key) ?? estimate) + (index > 0 ? gap : 0))
    })
    this.prefix.value = next
  }

  private firstRowEndingAtOrAfter(offset: number): number {
    let low = 0
    let high = this.keys.length
    while (low < high) {
      const middle = low + Math.floor((high - low) / 2)
      if (this.prefixAt(middle + 1) >= offset) high = middle
      else low = middle + 1
    }
    return low
  }

  private hiddenHeight(start: number, end: number): number {
    if (end <= start) return 0
    // The gap before the first hidden row belongs to a rendered neighbour,
    // not to the spacer. Gaps between hidden rows stay in.
    return this.prefixAt(end) - this.prefixAt(start) - (start > 0 ? this.options.gap : 0)
  }

  /** Indexes of the rows in the range plus pinned rows, ascending. */
  private renderedIndexes(): number[] {
    const length = this.keys.length
    const rendered = new Set<number>()
    for (let index = this.range.value.start; index < this.range.value.end; index += 1) {
      if (index >= 0 && index < length) rendered.add(index)
    }
    for (const key of this.pinned.value) {
      const index = this.indexes.get(key)
      if (index !== undefined && rendered.size < MAX_PINNED_ROWS) rendered.add(index)
    }
    return [...rendered].sort((a, b) => a - b)
  }
}

export function useVirtualRows(options: VirtualRowsOptions): VirtualRows {
  return new VirtualRows(options)
}
