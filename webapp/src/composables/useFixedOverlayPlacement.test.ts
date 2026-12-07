import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

import { FakeResizeObserver } from '@/components/observers.fixtures'
import { useFixedOverlayPlacement } from './useFixedOverlayPlacement'

/** Keeps the callback so a test can report a size change. */
class Observer extends FakeResizeObserver {
  static last: Observer | null = null
  disconnected = false
  constructor(readonly callback: () => void) {
    super()
    Observer.last = this
  }
  override disconnect(): void {
    super.disconnect()
    this.disconnected = true
  }
}

/** A host element measured at `[x, y, width, height]`. */
function host(box: [number, number, number, number] = [10, 20, 300, 200]): HTMLElement {
  const element = document.createElement('div')
  document.body.append(element)
  element.getBoundingClientRect = () => new DOMRect(...box)
  return element
}

beforeEach(() => {
  vi.stubGlobal('ResizeObserver', Observer)
})

afterEach(() => {
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('useFixedOverlayPlacement', () => {
  it('covers the active host and follows its size', () => {
    const element = host()
    const surface = ref<HTMLElement | null>(document.createElement('iframe'))
    const overlay = useFixedOverlayPlacement({ activeHost: () => element, surface, zIndex: '30' })
    overlay.start()
    expect(overlay.style.value).toMatchObject({
      position: 'fixed',
      left: '10px',
      top: '20px',
      width: '300px',
      height: '200px',
      zIndex: '30',
      visibility: 'visible',
      pointerEvents: 'auto',
    })
    expect([overlay.width.value, overlay.height.value]).toEqual([300, 200])
    element.getBoundingClientRect = () => new DOMRect(0, 0, 640, 480)
    Observer.last?.callback()
    expect(overlay.width.value).toBe(640)
    overlay.stop()
    expect(Observer.last?.disconnected).toBe(true)
  })

  it('hides over a host that is off screen, empty or hidden', () => {
    const surface = ref<HTMLElement | null>(document.createElement('iframe'))
    const hidden = host()
    hidden.style.visibility = 'hidden'
    for (const element of [host([5000, 20, 300, 200]), host([10, 20, 0, 200]), hidden]) {
      const overlay = useFixedOverlayPlacement({ activeHost: () => element, surface, zIndex: '1' })
      overlay.refresh()
      expect(overlay.style.value.visibility).toBe('hidden')
      expect(overlay.style.value.pointerEvents).toBe('none')
      expect(overlay.width.value).toBe(0)
    }
  })

  it('parks the surface off screen without a host or surface', () => {
    const element = host()
    const surface = ref<HTMLElement | null>(null)
    let active: HTMLElement | null = element
    const overlay = useFixedOverlayPlacement({ activeHost: () => active, surface, zIndex: '1' })
    overlay.refresh()
    expect(overlay.style.value).toMatchObject({ left: '-10000px', visibility: 'hidden' })
    surface.value = document.createElement('iframe')
    overlay.refresh()
    expect(overlay.width.value).toBe(300)
    // A late size report of the previous host must not move the surface.
    const first = Observer.last
    active = host([400, 300, 100, 100])
    element.getBoundingClientRect = () => new DOMRect(0, 0, 999, 999)
    first?.callback()
    expect(overlay.width.value).toBe(300)
    active = null
    overlay.refresh()
    expect(overlay.style.value.left).toBe('-10000px')
    expect(overlay.height.value).toBe(0)
  })

  it('re-measures on window resize until stopped', () => {
    let left = 10
    const element = host()
    element.getBoundingClientRect = () => new DOMRect(left, 20, 300, 200)
    const surface = ref<HTMLElement | null>(document.createElement('iframe'))
    const overlay = useFixedOverlayPlacement({ activeHost: () => element, surface, zIndex: '1' })
    overlay.start()
    left = 50
    window.dispatchEvent(new Event('resize'))
    expect(overlay.style.value.left).toBe('50px')
    overlay.stop()
    left = 90
    window.dispatchEvent(new Event('resize'))
    expect(overlay.style.value.left).toBe('50px')
  })
})
