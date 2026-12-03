/**
 * Keep a fixed-position surface exactly over whichever host element is
 * active, without moving the surface in the DOM (a moved iframe reloads).
 */
import { ref } from 'vue'
import type { CSSProperties, Ref } from 'vue'

const HIDDEN: CSSProperties = { left: '-10000px', visibility: 'hidden', pointerEvents: 'none' }

/** The host shows on screen: displayed, visible, non-empty and inside the viewport. */
function hostVisible(rect: DOMRect, style: CSSStyleDeclaration): boolean {
  const intersectsViewport =
    rect.right > 0 &&
    rect.bottom > 0 &&
    rect.left < window.innerWidth &&
    rect.top < window.innerHeight
  const shown = style.display !== 'none' && style.visibility !== 'hidden'
  return shown && rect.width > 0 && rect.height > 0 && intersectsViewport
}

function placedOver(rect: DOMRect, visible: boolean, zIndex: string): CSSProperties {
  return {
    position: 'fixed',
    left: `${String(rect.left)}px`,
    top: `${String(rect.top)}px`,
    width: `${String(rect.width)}px`,
    height: `${String(rect.height)}px`,
    zIndex,
    visibility: visible ? 'visible' : 'hidden',
    pointerEvents: visible ? 'auto' : 'none',
  }
}

export interface FixedOverlayOptions {
  /** The element the surface should cover now. */
  activeHost: () => HTMLElement | null
  surface: Ref<HTMLElement | null>
  zIndex: string
}

export function useFixedOverlayPlacement({ activeHost, surface, zIndex }: FixedOverlayOptions) {
  const style = ref<CSSProperties>({
    position: 'fixed',
    top: '0',
    width: '1px',
    height: '1px',
    zIndex,
    ...HIDDEN,
  })
  /** Size of the covered host while it is visible; zero otherwise. */
  const width = ref(0)
  const height = ref(0)
  let observer: ResizeObserver | null = null

  function hide(): void {
    width.value = 0
    height.value = 0
    style.value = { ...style.value, ...HIDDEN }
  }

  /** Re-measure the active host and follow its size changes. */
  function refresh(): void {
    observer?.disconnect()
    observer = null
    const host = activeHost()
    if (!host || !surface.value) {
      hide()
      return
    }
    const update = (): void => {
      if (activeHost() !== host || !surface.value) return
      const rect = host.getBoundingClientRect()
      const visible = hostVisible(rect, window.getComputedStyle(host))
      width.value = visible ? rect.width : 0
      height.value = visible ? rect.height : 0
      style.value = placedOver(rect, visible, zIndex)
    }
    update()
    observer = new ResizeObserver(update)
    observer.observe(host)
  }

  /** Follow window resizes and scrolling of any ancestor. */
  function start(): void {
    window.addEventListener('resize', refresh)
    window.addEventListener('scroll', refresh, true)
    refresh()
  }

  function stop(): void {
    window.removeEventListener('resize', refresh)
    window.removeEventListener('scroll', refresh, true)
    observer?.disconnect()
    observer = null
  }

  return { style, width, height, refresh, start, stop }
}
