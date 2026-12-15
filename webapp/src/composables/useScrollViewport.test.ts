import { afterEach, describe, expect, it } from 'vitest'
import { ref } from 'vue'

import { findScrollViewport, useScrollViewport } from './useScrollViewport'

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

afterEach(() => {
  document.body.innerHTML = ''
  window.scrollY = 0
})

describe('useScrollViewport', () => {
  it('finds the ScrollArea viewport in or at the section root', () => {
    const { root, viewport } = sectionWith(300)
    expect(findScrollViewport(root)).toBe(viewport)
    expect(findScrollViewport(viewport)).toBe(viewport)
    expect(findScrollViewport(null)).toBeNull()
  })

  it('follows the viewport while attached', () => {
    const { root, viewport } = sectionWith(300)
    const scroll = useScrollViewport(ref(root))
    scroll.attachScrollTracking()
    expect(scroll.scrollHost.value).toBe(viewport)
    expect(scroll.visibleHeight()).toBe(300)
    viewport.scrollTop = 120
    viewport.dispatchEvent(new Event('scroll'))
    expect(scroll.scrollTop.value).toBe(120)

    scroll.detachScrollTracking()
    expect(scroll.scrollHost.value).toBeNull()
    viewport.scrollTop = 240
    viewport.dispatchEvent(new Event('scroll'))
    expect(scroll.scrollTop.value).toBe(120)
  })

  it('falls back to the window and assumes a height without layout', () => {
    const scroll = useScrollViewport(ref(document.createElement('section')))
    scroll.attachScrollTracking()
    window.scrollY = 50
    window.dispatchEvent(new Event('scroll'))
    expect(scroll.scrollTop.value).toBe(50)
    scroll.detachScrollTracking()
    window.scrollY = 90
    window.dispatchEvent(new Event('scroll'))
    expect(scroll.scrollTop.value).toBe(50)

    const { root } = sectionWith(0)
    const unlaid = useScrollViewport(ref(root))
    unlaid.attachScrollTracking()
    // jsdom has no layout: a typical viewport is assumed.
    expect(unlaid.visibleHeight()).toBe(480)
  })
})
