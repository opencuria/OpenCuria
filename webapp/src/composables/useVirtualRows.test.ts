import { describe, expect, it } from 'vitest'
import { useVirtualRows } from './useVirtualRows'

function keys(count: number): string[] {
  return Array.from({ length: count }, (_, index) => `row-${String(index)}`)
}

describe('useVirtualRows', () => {
  it('renders the tail and stands in for hidden rows with exact spacers', () => {
    const rows = useVirtualRows({ estimate: 100, gap: 10 })
    expect(rows.sync(keys(50))).toBe(true)
    rows.showTail()
    expect(rows.range.value).toEqual({ start: 30, end: 50 })

    const [first, second] = rows.segments()
    // Rows 0..29 with 29 inner gaps; the gap before row 30 belongs to row 30.
    expect(first).toEqual({ kind: 'gap', id: 'gap-0-30', height: 30 * 100 + 29 * 10 })
    expect(second).toEqual({ kind: 'row', index: 30 })
    expect(rows.segments()).toHaveLength(21)
  })

  it('keeps measured heights by key and forgets removed rows', () => {
    const rows = useVirtualRows({ estimate: 100, gap: 0 })
    rows.sync(keys(3))
    rows.setHeights(new Map([['row-1', 40]]))
    expect(rows.knownHeight('row-1')).toBe(40)
    expect(rows.knownHeight('row-2')).toBe(100)

    expect(rows.sync(keys(3))).toBe(false)
    rows.sync(['row-0', 'row-2'])
    expect(rows.hasRow('row-1')).toBe(false)
    expect(rows.knownHeight('row-1')).toBe(100)
  })

  it('keeps the same rows rendered when rows are added in front', () => {
    const rows = useVirtualRows({ estimate: 100, gap: 0 })
    const shown = keys(30)
    rows.sync(shown)
    rows.setRange({ start: 2, end: 12 })
    rows.sync(['older-0', 'older-1', 'older-2', ...shown])
    expect(rows.range.value).toEqual({ start: 5, end: 15 })
  })

  it('computes the range around the viewport with overscan', () => {
    const rows = useVirtualRows({ estimate: 100, gap: 0 })
    rows.sync(keys(100))
    expect(rows.rangeFor(1000, 1500)).toEqual({ start: 4, end: 20 })
    expect(rows.rangeFor(0, 10_000)).toEqual({ start: 0, end: 40 })
  })

  it('renders pinned rows outside the range until the list is reset', () => {
    const rows = useVirtualRows({ estimate: 100, gap: 0 })
    rows.sync(keys(50))
    rows.showTail()
    rows.pin('row-2', true)
    expect(rows.segments().slice(0, 3)).toEqual([
      { kind: 'gap', id: 'gap-0-2', height: 200 },
      { kind: 'row', index: 2 },
      { kind: 'gap', id: 'gap-3-30', height: 2700 },
    ])
    rows.pin('row-2', false)
    expect(rows.pinned.value.size).toBe(0)

    rows.pin('row-5', true)
    rows.setHeights(new Map([['row-0', 10]]))
    rows.reset()
    expect(rows.pinned.value.size).toBe(0)
    expect(rows.knownHeight('row-0')).toBe(100)
  })
})
