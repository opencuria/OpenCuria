import { afterEach, describe, expect, it } from 'vitest'
import { computed, ref } from 'vue'
import { GIT_GRAPH_GRID_Y } from '@opencuria/chat-core/gitGraph'

import { graphCommit } from '@/components/git/gitCommits.fixtures'
import { useGitGraphWindow } from './useGitGraphWindow'

const ROW = GIT_GRAPH_GRID_Y

/** A ScrollArea viewport of `height` px inside a section root. */
function sectionWith(height: number) {
  const root = document.createElement('section')
  const viewport = document.createElement('div')
  viewport.dataset['slot'] = 'scroll-area-viewport'
  Object.defineProperty(viewport, 'clientHeight', { value: height })
  root.append(viewport)
  document.body.append(root)
  return { root, viewport }
}

function graph(count: number, options: { expanded?: number; expandY?: number } = {}) {
  const commits = Array.from({ length: count }, (_, index) => graphCommit(`c${String(index)}`))
  const root = ref<HTMLElement | null>(null)
  const window = useGitGraphWindow({
    commits: computed(() => commits),
    expandedIndex: computed(() => options.expanded ?? -1),
    expandY: computed(() => options.expandY ?? 0),
    vertexColours: computed(() => commits.map((_, index) => index % 3)),
    renderedBranches: computed(() => [
      { colour: 1, d: `M 10 0 L 10 ${String(ROW * 5)}` },
      { colour: 2, d: `M 20 ${String(ROW * (count - 2))} L 20 ${String(ROW * count)}` },
      { colour: 3, d: 'curve' },
      { colour: 4, d: '' },
    ]),
    renderedNodes: computed(() => commits.map((commit) => ({ hash: commit.hash }))),
    root,
    headerHeight: 0,
  })
  return { window, root, commits }
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('useGitGraphWindow', () => {
  it('renders only the rows around the viewport with spacers for the rest', () => {
    const { window, root } = graph(500)
    const { root: section, viewport } = sectionWith(ROW * 10)
    root.value = section
    window.attachScrollTracking()
    const rows = window.visibleRows.value
    expect(rows[0]?.index).toBe(0)
    expect(rows.length).toBe(10 + 20)
    expect(rows[1]?.colour).toBe(1)
    expect(window.topSpacerHeight.value).toBe(0)
    expect(window.bottomSpacerHeight.value).toBe((500 - rows.length) * ROW)
    viewport.scrollTop = ROW * 200
    viewport.dispatchEvent(new Event('scroll'))
    expect(window.visibleRows.value[0]?.index).toBe(180)
    expect(window.topSpacerHeight.value).toBe(180 * ROW)
    expect(window.visibleNodes.value.map((node) => node.hash)).toContain('c200')
    expect(window.visibleNodes.value.map((node) => node.hash)).not.toContain('c0')
  })

  it('keeps the rendered rows while scrolling within a row', () => {
    const { window, root } = graph(500)
    const { root: section, viewport } = sectionWith(ROW * 10)
    root.value = section
    window.attachScrollTracking()
    viewport.scrollTop = ROW * 100 + 1
    viewport.dispatchEvent(new Event('scroll'))
    const rows = window.visibleRows.value
    const nodes = window.visibleNodes.value
    viewport.scrollTop = ROW * 100 + ROW / 2
    viewport.dispatchEvent(new Event('scroll'))
    expect(window.visibleRows.value).toBe(rows)
    expect(window.visibleNodes.value).toBe(nodes)
    viewport.scrollTop = ROW * 101
    viewport.dispatchEvent(new Event('scroll'))
    expect(window.visibleRows.value[0]?.index).toBe(81)
  })

  it('keeps branch segments that meet the window and unparseable ones', () => {
    const { window } = graph(500)
    expect(window.visibleBranches.value.map((branch) => branch.colour)).toEqual([1, 3])
  })

  it('accounts for the taller expanded row', () => {
    // No viewport yet: 480 px (20 rows) are assumed; the expanded first row fills them.
    const { window } = graph(100, { expanded: 0, expandY: ROW * 50 })
    expect(window.visibleRows.value).toHaveLength(1 + 20)
    expect(window.bottomSpacerHeight.value).toBe(150 * ROW - (21 + 50) * ROW)
    expect(graph(100).window.visibleRows.value).toHaveLength(20 + 20)
  })

  it('renders nothing for an empty history and stops tracking on detach', () => {
    const empty = graph(0).window
    expect(empty.visibleRows.value).toEqual([])
    expect(empty.bottomSpacerHeight.value).toBe(0)
    expect(empty.visibleBranches.value).toEqual([])
    const { window, root } = graph(500)
    const { root: section, viewport } = sectionWith(ROW * 10)
    root.value = section
    window.attachScrollTracking()
    expect(window.scrollHost.value).toBe(viewport)
    window.detachScrollTracking()
    expect(window.scrollHost.value).toBeNull()
    viewport.scrollTop = ROW * 300
    viewport.dispatchEvent(new Event('scroll'))
    expect(window.visibleRows.value[0]?.index).toBe(0)
    expect(window.visibleRows.value).toHaveLength(10 + 20)
  })
})
