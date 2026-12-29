import { afterEach, describe, expect, it } from 'vitest'
import { ref } from 'vue'

import { useRowWindow } from './useRowWindow'

const ROW = 24

/** A section whose ScrollArea viewport shows `rows` rows. */
function sectionShowing(rows: number) {
  const root = document.createElement('section')
  const viewport = document.createElement('div')
  viewport.dataset['slot'] = 'scroll-area-viewport'
  Object.defineProperty(viewport, 'clientHeight', { value: rows * ROW })
  root.append(viewport)
  document.body.append(root)
  return { root, viewport }
}

function scrollTo(viewport: HTMLElement, top: number): void {
  viewport.scrollTop = top
  viewport.dispatchEvent(new Event('scroll'))
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('useRowWindow', () => {
  it('renders the rows in view plus overscan, with spacers for the rest', () => {
    const { root, viewport } = sectionShowing(10)
    const count = ref(1000)
    const rows = useRowWindow({ count, rowHeight: ROW, root: ref(root), offset: 4 })
    rows.attachScrollTracking()
    // 10 rows in view, one partly shown, 10 below.
    expect(rows.range.value).toEqual({ start: 0, end: 21 })
    expect(rows.topSpacerHeight.value).toBe(0)
    expect(rows.bottomSpacerHeight.value).toBe((1000 - 21) * ROW)

    scrollTo(viewport, 4 + 500 * ROW)
    expect(rows.range.value).toEqual({ start: 490, end: 521 })
    expect(rows.topSpacerHeight.value).toBe(490 * ROW)
    expect(rows.bottomSpacerHeight.value).toBe((1000 - 521) * ROW)
  })

  it('keeps the window while scrolling within a row', () => {
    const { root, viewport } = sectionShowing(10)
    const rows = useRowWindow({ count: ref(100), rowHeight: ROW, root: ref(root) })
    rows.attachScrollTracking()
    scrollTo(viewport, 40 * ROW)
    const range = rows.range.value
    scrollTo(viewport, 40 * ROW + ROW / 2)
    expect(rows.range.value).toBe(range)
    scrollTo(viewport, 41 * ROW)
    expect(rows.range.value).not.toBe(range)
  })

  it('stays within the rows when the list is short or shrinks', () => {
    const { root, viewport } = sectionShowing(10)
    const count = ref(5)
    const rows = useRowWindow({ count, rowHeight: ROW, root: ref(root) })
    rows.attachScrollTracking()
    expect(rows.range.value).toEqual({ start: 0, end: 5 })
    expect(rows.bottomSpacerHeight.value).toBe(0)

    count.value = 1000
    scrollTo(viewport, 900 * ROW)
    count.value = 3
    expect(rows.range.value).toEqual({ start: 3, end: 3 })
    expect(rows.topSpacerHeight.value).toBe(3 * ROW)
    expect(rows.bottomSpacerHeight.value).toBe(0)
    rows.detachScrollTracking()
  })
})
